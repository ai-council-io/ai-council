"""Applying knowledge-review verdicts as marks (ADR-195 §6, KC-2.7, KC-2.19).

## What it does not do

- It reviews nothing and judges no ground: a verdict reaches it answered, its quotes found word for
  word, and — where the project names a second opinion — that opinion's word on it recorded.
- It rewrites no entry and hides none (R-KR-48). It writes POSITIONS — what review found about an
  entry on a line — and the marks there: "outdated since C" for a description the code contradicts,
  "the code diverges since C" for a decision the code departs from, "replaced by", "disputes". The
  author's text stays as written (R-KR-22), and delivery hands the entry over whole with its marks.
- It holds a verdict only when the run says the project's second opinion did not confirm it
  (``held_because``, R-KR-51, KC-2.18), and a held verdict is applied by nobody (KR-32): until then
  a person's application was its confirmation, the form the owner rejected on 2026-10-14 — a person
  is not the instrument that settles what the system could not. The journal shows it as held with
  its cause; a newer verdict on the same task and line supersedes it. Nothing else holds — the
  precision floor, the agreement of passes and the hiding actions were withdrawn with KC-D7
  (R-KR-17…20).
- It merges no duplicates. A duplicate is a replacement of the older entry (R-KR-43).
- It does not apply a verdict of the withdrawn open review (KC-2.4): that verdict restated an entry
  in the reviewer's words, and review restates nothing now. It is refused with its cause.
- It does not know the fingerprints of a commit the line has left — until the sweep completes them
  from git (KR-14, `claim_measuring`). A code verdict's code is read when the answer is recorded,
  while the line still stands on the commit checked; one recorded after the line moved names its
  symbols with `UNKNOWN_FINGERPRINT`, and the reader is told the check is not compared yet
  (``check_pending``), never that the code moved. The next pass fills every symbol whose file did not
  change between the two commits; what stays unknown is a symbol whose file changed, raised as a state
  of its own — the carry (KR-12) answers it while nothing the verdict read is in it, the model
  otherwise. A decision's remainder stays pending until its symbol moves (KR-7 gives it no code task).
- It holds the code a verdict QUOTED only where the worker placed the quote (``file``/``line`` on a
  ``code`` or ``diff`` ground, KR-13). Not held, and counted on the request as ``grounds_unanchored``:
  a quote at the module level of a parsed file (such a file is never measured whole — R-KR-57), in a
  file the line does not hold or two repositories name alike, in a symbol never measured, or on a
  commit the line has left (the completion places it later when its file did not change — KR-14). A
  ground recorded by a worker older than KR-13 carries no place and adds nothing. A quoted symbol
  joins the check and never ``checked_symbols``: that stays what the reviewer named, and for a quoted
  symbol the fact the carry checks is the quote itself (KR-12).
- A pair verdict writes its two positions in one delta, but each is judged on its own (an entry
  edited since the reviewer read it is refused — R-KR-23). The two texts are compared with what the
  reviewer read before the delta, so only an edit inside that window can leave the target's
  position written without the relation; it carries no mark, and the edit asks again.

## What it does

1. **Capture** (`capture_code_checks`), right after an answer is recorded: the symbols a code verdict
   speaks of — the code the entry is bound to on its own and the symbols the reviewer checked, or,
   when that is nothing, the files under the whole parts of the code the entry is bound to
   (R-KR-57) — and, with either, the narrowest symbol each of its placed quotes lies in (KR-13), with
   their fingerprints on the line, if the line still stands on the commit checked.
2. **Judge** (`apply_answered_reviews`): per task and line the newest answered verdict counts and
   older ones are superseded; a verdict the run held is a proposal with its reason.
3. **Plan** (`plan_code_verdict`, `plan_pair_verdict`, pure): a code verdict becomes one operation on
   the entry's position on the line — an add over no position, a change over the one the reviewer
   was handed. The kind decides what "no longer holds" marks (R-KR-13…15): a description is outdated
   once the code is at least as new as the entry, a decision keeps its position and carries the
   commit the code diverged at, a measurement keeps its date and is never marked by code. A pair
   verdict becomes a relation from one entry's position to the other's — «replaces» (R-KR-25) or
   «disputes» (R-KR-31) — written with the position that carries it, and the other's when the line
   reads none for it yet.
4. **Apply** as one delta per verdict (`claims.apply_claim_delta`): a delta holds one operation per
   entry, and a pair verdict and a code verdict may both touch one entry in one pass. Compare-and-set
   on each entry's content_hash (an entry edited since it was read is stale — R-KR-23) and on the
   position's state_hash; the write is read back, and a mismatch is an alarm on the panel (R-KR-24),
   not a log line.
5. **Undo** (`undo_application`): the inverse delta; the request reads as undone and is never
   applied again on its own.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.knowledge_review import (
    DISPUTES,
    OUTDATED,
    REPLACED_BY,
    REPLACES,
    ground_place,
    is_task_verdict,
    reviewer_model,
)

from graph_service.domain import claim_revision_conflicts, described_commit, visibility
from graph_service.domain.claim_hold import settle_hold
from graph_service.domain.claim_line_text import (
    LIVE_ON_THE_LINE,
    NOTHING_BOUND,
    Bound,
    EntryNow,
    ReviewLine,
    address_batches,
    applier_entries,
    entries_by_line,
    line_text_scope,
)
from graph_service.domain.claim_plan import CAUSE_NOTHING_TO_MARK, Plan, entry_refusal
from graph_service.domain.claim_review_queue import LINE_CYPHER
from graph_service.domain.claim_reviews import (
    APPLICATION_APPLIED,
    APPLICATION_HELD,
    APPLICATION_MISMATCHED,
    APPLICATION_REFUSED,
    APPLICATION_STALE,
    APPLICATION_SUPERSEDED,
    APPLICATION_UNDONE,
    HELD_SPELLINGS,
    RAISE_STATEMENT_ROWS,
    REQUEST_ANSWERED,
    line_checkout,
)
from graph_service.domain.claims import (
    REFUSED_CLAIM_CHANGED,
    REFUSED_ENTRY_CHANGED,
    UNKNOWN_FINGERPRINT,
    ClaimContent,
    ClaimOp,
    CodeCheck,
    DeltaOutcome,
    Dispute,
    Ground,
    LineSymbol,
    Provenance,
    StoredClaim,
    Supersession,
    UndoOutcome,
    apply_claim_delta,
    claim_fqn_for,
    code_check_on_line,
    content_of,
    entity_identity,
    entry_positions,
    fine_bound,
    line_layers,
    named_identities,
    names_in_text,
    resolve_names_on_line,
    stand_in_code,
    stored_flag,
    symbols_on_line,
    undo_claim_delta,
    whole_part_bound,
)
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.file_scope import entities_for_paths
from graph_service.domain.knowledge.revision_select import SELECTED_TEXT
from graph_service.domain.search import REPO_SEGMENTS_CYPHER

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

APPLICATION_STATES = frozenset({
    APPLICATION_APPLIED, APPLICATION_HELD, APPLICATION_STALE, APPLICATION_SUPERSEDED,
    APPLICATION_REFUSED, APPLICATION_MISMATCHED, APPLICATION_UNDONE,
})
#: The states the applier judges again on its own: not judged yet, and held — never to apply it, but
#: so that a newer verdict applied supersedes it and a row stored as ``proposed`` before KR-32 is
#: rewritten ``held``. An undone verdict is closed: nobody applies it again.
_OPEN_STATES = ("", *HELD_SPELLINGS)

#: Verdicts one application pass judges — the sweep's pass over a project, at most; the rest wait
#: for the next pass, oldest first, and the pass says how many it left (`ApplicationReport.left`).
APPLY_LIMIT = 2_000
#: Rows per statement of a read or a write the pass packs — ADR-190's bound on what one statement
#: packs on the event loop, the sweep's own (`claim_reviews.RAISE_STATEMENT_ROWS`).
STATEMENT_ROWS = RAISE_STATEMENT_ROWS

CAUSE_OPEN_FORM = (
    "a verdict of the withdrawn open review — it restated the entry in the reviewer's words, and "
    "review now marks an entry instead of restating it (KC-2.19, R-KR-48); nothing was applied"
)


# ---------------------------------------------------------------------------
# What a verdict is
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReviewedVerdict:
    """An answered request, as the applier reads it."""

    request_fqn: str
    #: `KNOWLEDGE_REVIEW_TASK_CODE` or `KNOWLEDGE_REVIEW_TASK_PAIR`.
    task: str
    entry_fqn: str
    #: A pair's other entry; "" for a code task.
    other_entry_fqn: str
    line_fqn: str
    incarnation: str
    answer: Mapping[str, Any]
    #: The entry's content_hash the reviewer read, the other entry's for a pair, and the state_hash
    #: of the position this line held when it was handed the material — None for a request leased
    #: before that was recorded.
    reviewed_hash: str
    other_reviewed_hash: str
    position_hash: str | None
    checked_sha: str
    checked_committed_at: str
    #: The fingerprints read when the answer was recorded — None when they were not.
    fingerprints: Mapping[str, str] | None
    unresolved: tuple[str, ...]
    run_id: str
    model: str
    answered_by: tuple[str, ...]
    first_answered_by: tuple[str, ...]
    confirmed_by: tuple[str, ...]
    passes: int
    prompt_identity: str
    answered_at: str
    #: Why the run left it to a person — its second opinion did not confirm its marks.
    held_because: tuple[str, ...] = ()
    #: Which tier of the review answered it — `short` (one toolless call) or `agent` (KR-8).
    #: Empty for a request answered by a worker older than the field. It rides onto every
    #: journal row the verdict writes, because an applied verdict leaves the Proposals road
    #: and the journal is where a reader then finds it.
    tier: str = ""
    application: str = ""
    #: The form the lease asked a code task in (KC-2.35, `claim_review_queue.asks_whole`): True —
    #: whole, False — a change over a position checked whole; None — leased before the form was
    #: recorded, so nothing is known of it.
    asked_whole: bool | None = None

    @property
    def reviewer(self) -> tuple[str, str]:
        """Who gave it — the prompt and the model of the first pass (R-KR-20)."""
        return self.prompt_identity, reviewer_model(self.first_answered_by or self.answered_by)

    @property
    def key(self) -> tuple[str, str, str, str, str]:
        """The task and line it answers for: the newest verdict per key counts."""
        return self.task, self.entry_fqn, self.other_entry_fqn, self.line_fqn, self.incarnation


@dataclass
class ApplicationReport:
    deltas: list[str] = field(default_factory=list)
    #: Answers no pass has judged yet — more than one pass judges (`APPLY_LIMIT`); the next pass
    #: takes them first. 0 — every answer was judged at least once. Held proposals are judged again
    #: in turn and are not counted here.
    left: int = 0
    #: Per request: the state it ended in and why — what a person's application answers with.
    states: dict[str, tuple[str, str]] = field(default_factory=dict)

    @property
    def counts(self) -> Counter[str]:
        """How many verdicts ended in each state."""
        return Counter(state for state, _ in self.states.values())


# ---------------------------------------------------------------------------
# Planning — pure
# ---------------------------------------------------------------------------


def _text(value: object) -> str:
    return str(value or "").strip()


def _provenance(verdict: ReviewedVerdict) -> Provenance:
    return Provenance(
        review_run=verdict.run_id,
        model=verdict.reviewer[1] or verdict.model,
        passes=({
            "passes": str(verdict.passes),
            "answered_by": ",".join(verdict.answered_by),
            "confirmed_by": ",".join(verdict.confirmed_by),
            "prompt_identity": verdict.prompt_identity,
        },),
    )


def _evidence(verdict: ReviewedVerdict) -> tuple[dict[str, str], ...]:
    return tuple(
        {k: _text(g.get(k)) for k in ("source", "ref", "quote")}
        for g in verdict.answer.get("grounds") or [] if isinstance(g, dict)
    )


def _review_fields(verdict: ReviewedVerdict) -> dict[str, Any]:
    """What every operation a verdict becomes carries from it: who reviewed and how, the answer and
    its evidence, the request it answers, and the tier that answered it (KR-8) — said once, so an
    operation cannot be journalled without the tier its row names."""
    return {
        "provenance": _provenance(verdict), "verdict": dict(verdict.answer),
        "evidence": _evidence(verdict), "request_fqn": verdict.request_fqn, "tier": verdict.tier,
    }


def plan_code_verdict(verdict: ReviewedVerdict, *, entry: EntryNow | None, check: CodeCheck) -> Plan:
    """The operation a code task's verdict becomes on its entry's position on its line (R-KR-13…15).

    An entry that holds is recorded as checked on this code — what the next change is measured
    from — and carries no mark. One that no longer holds is marked: a description outdated since the
    commit checked (when that code is at least as new as the entry — `claims.is_outdated`), a
    decision as the code diverging from it. A measurement keeps its date and is never marked by code.
    """
    refusal = entry_refusal(entry, verdict.reviewed_hash)
    if refusal is not None:
        return refusal
    assert entry is not None  # noqa: S101 — `entry_refusal` answered for None
    held_hash = verdict.position_hash or ""
    op = ClaimOp(
        op="change" if held_hash else "add",
        entry_fqn=verdict.entry_fqn,
        entry_hash_read=verdict.reviewed_hash,
        claim_hash_read=held_hash,
        content=_code_content(verdict, entry, check),
        **_review_fields(verdict),
    )
    return Plan(ops=(op,), state=APPLICATION_APPLIED)


def _code_content(verdict: ReviewedVerdict, entry: EntryNow, check: CodeCheck) -> ClaimContent:
    """What a code verdict found about its entry on the code ``check`` names, and what it read."""
    kind = _text(verdict.answer.get("kind"))
    diverges = _text(verdict.answer.get("still_holds")) == OUTDATED and kind != "measurement"
    return ClaimContent(
        kind=kind,  # type: ignore[arg-type] — `claims.invalid_reason` judges the kind
        check=check,
        measured_at=(entry.written_at or verdict.answered_at) if kind == "measurement" else "",
        diverges_since=verdict.checked_sha if diverges else "",
        divergence=(
            _text(verdict.answer.get("what")) or _text(verdict.answer.get("divergence"))
            or "the code does not do what it says"
        ) if diverges else "",
        code_committed_at=verdict.checked_committed_at,
        written_at=entry.written_at,
        # Either form leaves the position checked whole: a change check is leased only over a
        # position that was (`asks_whole`), and compare-and-set holds that position until this
        # verdict lands. A request leased before the form was recorded leaves it unsaid.
        checked_whole=True if verdict.asked_whole is not None else None,
        **_reading(verdict, check),
    )


def _reading(verdict: ReviewedVerdict, check: CodeCheck) -> dict[str, Any]:
    """What a code verdict READ, for its position (KR-10): the identities of its check that the names
    it gave as checked mean, and its grounds verbatim."""
    names = [_text(n) for n in verdict.answer.get("checked_symbols") or []]
    return {
        "checked_symbols": named_identities(names, check.fingerprints),
        "grounds": tuple(Ground(**g) for g in _evidence(verdict)),
    }


#: A dispute must carry words (`claims.invalid_reason`); a verdict without them says only this. A
#: supersession has no such stand-in: without words it is told as one said without them (KR-41).
_UNWORDED_DISPUTE = "the reviewer found the two contradict"


def plan_pair_verdict(
    verdict: ReviewedVerdict,
    *,
    project_id: str,
    incarnation: str,
    entries: Mapping[str, EntryNow],
    positions: Mapping[str, StoredClaim],
) -> Plan:
    """The operations a pair task's verdict becomes on the line (R-KR-25, R-KR-31, R-KR-43).

    ``positions`` are the two entries' positions as the line reads them — its own or borrowed. A
    relation leaves the position of the replacing entry (or the newer one of a dispute) ON THIS LINE
    — written there, a borrowed one copied — and enters the other's position as the line reads it,
    which is written here first, carrying nothing, when the line reads none. "Alongside" marks
    nothing. A verdict on two texts of ONE entry is not planned here (`claim_revision_conflicts.plan_verdict`).
    """
    relation = _text(verdict.answer.get("relation"))
    if relation not in (REPLACES, REPLACED_BY, DISPUTES):
        return Plan(state=APPLICATION_APPLIED, cause=CAUSE_NOTHING_TO_MARK)
    hashes = {verdict.entry_fqn: verdict.reviewed_hash, verdict.other_entry_fqn: verdict.other_reviewed_hash}
    for fqn, read_hash in hashes.items():
        refusal = entry_refusal(entries.get(fqn), read_hash)
        if refusal is not None:
            return refusal
    source, target = (
        (verdict.other_entry_fqn, verdict.entry_fqn) if relation == REPLACED_BY
        else (verdict.entry_fqn, verdict.other_entry_fqn)
    )
    ops: list[ClaimOp] = []
    target_claim = positions.get(target)
    if target_claim is None:
        ops.append(ClaimOp(
            op="add", entry_fqn=target, entry_hash_read=hashes[target],
            content=ClaimContent(kind="", check=CodeCheck(commit="")), **_review_fields(verdict),
        ))
        target_fqn = claim_fqn_for(project_id, target, verdict.line_fqn, incarnation)
    else:
        target_fqn = target_claim.fqn
    held = positions.get(source)
    own = held is not None and held.line_fqn == verdict.line_fqn
    words = _text(verdict.answer.get("what"))
    ops.append(ClaimOp(
        op="change" if own else "add",
        entry_fqn=source,
        entry_hash_read=hashes[source],
        claim_hash_read=held.state_hash if own and held is not None else "",
        content=content_of(held) if held is not None else ClaimContent(kind="", check=CodeCheck(commit="")),
        supersedes=(Supersession(target_fqn, verdict.checked_sha, words),) if relation != DISPUTES else (),
        disputes=(Dispute(target_fqn, words or _UNWORDED_DISPUTE),) if relation == DISPUTES else (),
        **_review_fields(verdict),
    ))
    return Plan(ops=tuple(ops), state=APPLICATION_APPLIED)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

_VERDICT_FIELDS = """
       r.fqn AS fqn, coalesce(r.task, $code) AS task, r.entry_fqn AS entry_fqn,
       coalesce(r.other_entry_fqn, '') AS other_entry_fqn, r.line_fqn AS line_fqn,
       coalesce(r.incarnation, '1') AS incarnation, coalesce(r.answer, '') AS answer,
       coalesce(r.reviewed_hash, '') AS reviewed_hash,
       coalesce(r.other_reviewed_hash, '') AS other_reviewed_hash, r.position_hash AS position_hash,
       coalesce(r.checked_sha, '') AS checked_sha,
       coalesce(r.checked_committed_at, '') AS checked_committed_at,
       r.checked_fingerprints AS fingerprints, coalesce(r.checked_unresolved, '[]') AS unresolved,
       coalesce(r.run_id, '') AS run_id, coalesce(r.model, '') AS model,
       coalesce(r.answered_by, []) AS answered_by, coalesce(r.first_answered_by, []) AS first_answered_by,
       coalesce(r.confirmed_by, []) AS confirmed_by, coalesce(r.passes, 0) AS passes,
       coalesce(r.prompt_identity, '') AS prompt_identity, coalesce(toString(r.answered_at), '') AS answered_at,
       coalesce(r.held_because, []) AS held_because, coalesce(r.application, '') AS application,
       coalesce(r.tier, '') AS tier,
       r.asked_whole AS asked_whole
"""

#: What both reads of verdicts do with the answers their head found: the order and the bound of a pass, and whether
#: a newer verdict on the same task and line was applied (then this one is superseded).
_VERDICTS_OF_THE_HEAD = f"""
// Not judged yet first, then the held verdict judged longest ago: a backlog larger than one pass is
// worked through in turn, never the same oldest slice again and again.
WITH r ORDER BY CASE WHEN coalesce(r.application, '') = '' THEN 0 ELSE 1 END,
                coalesce(toString(r.application_at), ''), r.answered_at, r.fqn
LIMIT $limit
// Pinned: with the requests' indexes sampled empty the planner sought the newer verdicts by
// (project_id, application) and read every settled answer of the project per verdict (KR-59).
OPTIONAL MATCH (n:ClaimReviewRequest)
USING INDEX SEEK n:ClaimReviewRequest(project_id, entry_fqn)
WHERE n.project_id = $pid AND n.entry_fqn = r.entry_fqn AND n.line_fqn = r.line_fqn
  AND coalesce(n.other_entry_fqn, '') = coalesce(r.other_entry_fqn, '')
  AND coalesce(n.incarnation, '1') = coalesce(r.incarnation, '1') AND n.fqn <> r.fqn
  AND n.application IN $settled AND n.answered_at > r.answered_at
WITH r, count(n) AS newer_applied
RETURN {_VERDICT_FIELDS}, newer_applied
"""

#: A pass over the project's answers open to judgement, sought by their state (KR-45): an answer carries
#: `application` from the statement that records it, "" until judged, so the index holds every open one.
VERDICTS_CYPHER = """
// claim-application:verdicts
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(project_id, application)
WHERE r.project_id = $pid AND r.application IN $states AND r.status = $answered
""" + _VERDICTS_OF_THE_HEAD

#: The named answers — the ones a record just wrote — each found by its fqn, the rest a filter. One head per form
#: and the choice made by the caller (`_verdicts`): a statement asking ``$fqns IS NULL OR …`` gets one plan for both,
#: and the planner picked the one that reads every answer of the project (KR-45, as `to-pair` in KR-40).
NAMED_VERDICTS_CYPHER = """
// claim-application:verdicts-named
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(fqn)
WHERE r.fqn IN $fqns AND r.project_id = $pid AND r.status = $answered AND coalesce(r.application, '') IN $states
""" + _VERDICTS_OF_THE_HEAD

OPEN_COUNT_CYPHER = """
// claim-application:open-count
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(project_id, application)
WHERE r.project_id = $pid AND r.application IN $states AND r.status = $answered
RETURN count(r) AS n
"""

#: The entries verdicts on ONE line are about, as that line reads them (`claim_line_text`, BR-4.4d) — a held entry
#: among them, with why it is held: the old base asks about one, and its verdict settles the hold (`claim_hold`).
ENTRIES_CYPHER = f"""
// claim-application:entries
UNWIND $entries AS entry
MATCH (k:KnowledgeEntry {{fqn: entry}})
WITH k, {SELECTED_TEXT} AS text
OPTIONAL MATCH (k)-[:DOCUMENTS]->(e)
RETURN k.fqn AS fqn, coalesce(text.content_hash, '') AS content_hash,
       coalesce(toString(k.updated_at), '') AS written_at, coalesce(k.held_reason, '') AS held_reason,
       {delivery_visibility_filter("k", admit_held=True)} AND {LIVE_ON_THE_LINE} AS reviewable,
       collect(DISTINCT CASE WHEN {fine_bound("e")} THEN e.fqn END) AS bound,
       collect(DISTINCT CASE WHEN {whole_part_bound("e")} THEN e.fqn END) AS wide
"""

STATE_CYPHER = """
// claim-application:state
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.project_id = $pid AND r.status = $answered
SET r.application = row.application, r.application_cause = row.cause,
    r.application_at = $now, r.applied_by = row.by, r.deltas = row.deltas,
    r.mismatched = row.mismatched
RETURN r.fqn AS fqn
"""

CAPTURE_CYPHER = """
// claim-application:capture
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.project_id = $pid AND r.status = $answered AND r.checked_fingerprints IS NULL
SET r.checked_fingerprints = row.fingerprints, r.checked_unresolved = row.unresolved,
    r.checked_on_line = row.on_line, r.grounds_unanchored = row.unanchored
RETURN r.fqn AS fqn
"""

#: Of a verdict's quoted files, those measured WHOLE — a file no parser reads (`claims.fine_bound`,
#: R-KR-56). A parsed file is never one: watching it whole is the flow R-KR-57 measured and refused.
WHOLE_FILES_CYPHER = f"""
// claim-application:whole-files
MATCH (f:File) WHERE f.fqn IN $fqns AND {fine_bound("f")}
RETURN f.fqn AS fqn
"""


def _strings(value: object) -> tuple[str, ...]:
    return tuple(str(v) for v in value) if isinstance(value, list) else ()


def _parsed(row: Mapping[str, Any]) -> tuple[dict[str, Any], object, object] | None:
    """The three JSON texts an answered request carries — its answer, the fingerprints captured, the
    names left unresolved — or None when one is not JSON or the answer is not an object."""
    try:
        answer = json.loads(str(row.get("answer") or ""))
        fingerprints = row.get("fingerprints")
        captured = json.loads(str(fingerprints)) if fingerprints is not None else None
        unresolved = json.loads(str(row.get("unresolved") or "[]"))
    except ValueError:
        return None
    return (answer, captured, unresolved) if isinstance(answer, dict) else None


def _verdict(row: Mapping[str, Any]) -> ReviewedVerdict | None:
    parsed = _parsed(row)
    if parsed is None:
        return None
    answer, captured, unresolved = parsed
    position_hash = row.get("position_hash")
    return ReviewedVerdict(
        request_fqn=str(row["fqn"]),
        task=str(answer.get("form") or row.get("task") or KNOWLEDGE_REVIEW_TASK_CODE),
        entry_fqn=str(row["entry_fqn"]),
        other_entry_fqn=str(row.get("other_entry_fqn") or ""),
        line_fqn=str(row["line_fqn"]),
        incarnation=str(row.get("incarnation") or "1"),
        answer=answer,
        reviewed_hash=str(row.get("reviewed_hash") or ""),
        other_reviewed_hash=str(row.get("other_reviewed_hash") or ""),
        position_hash=None if position_hash is None else str(position_hash),
        checked_sha=str(row.get("checked_sha") or ""),
        checked_committed_at=str(row.get("checked_committed_at") or ""),
        fingerprints={str(k): str(v) for k, v in captured.items()} if isinstance(captured, dict) else None,
        unresolved=tuple(str(n) for n in unresolved) if isinstance(unresolved, list) else (),
        run_id=str(row.get("run_id") or ""),
        model=str(row.get("model") or ""),
        answered_by=_strings(row.get("answered_by")),
        first_answered_by=_strings(row.get("first_answered_by")),
        confirmed_by=_strings(row.get("confirmed_by")),
        passes=int(row.get("passes") or 0),
        prompt_identity=str(row.get("prompt_identity") or ""),
        answered_at=str(row.get("answered_at") or ""),
        held_because=_strings(row.get("held_because")),
        application=str(row.get("application") or ""),
        tier=str(row.get("tier") or ""),
        asked_whole=stored_flag(row.get("asked_whole")),
    )


# ---------------------------------------------------------------------------
# The code a verdict was checked on
# ---------------------------------------------------------------------------


def _names_text(verdict: ReviewedVerdict) -> str:
    return " ".join(f"`{_text(n)}`" for n in verdict.answer.get("checked_symbols") or [] if _text(n))


@dataclass(frozen=True)
class GroundAnchors:
    """The code a verdict's quotes lie in on the line, for its position's check (KR-13)."""

    #: The symbol (or the file measured whole) each placed quote lies in, with its fingerprint there.
    fingerprints: Mapping[str, str] = field(default_factory=dict)
    #: Placed quotes the check cannot hold: the module level of a parsed file, a file the line does
    #: not hold, a symbol never measured, a line the line has left — counted, never guessed.
    unanchored: int = 0


def lined_grounds(answer: Mapping[str, Any]) -> tuple[tuple[str, int], ...]:
    """Where the verdict's code and diff quotes lie, as the worker placed them — ``(file, line)``,
    the file relative to the repository; a ground recorded before KR-13 carries none."""
    return tuple(place for ground in answer.get("grounds") or [] if (place := ground_place(ground)))


def narrowest_holder(symbols: Iterable[LineSymbol], line: int) -> LineSymbol | None:
    """The function or class whose lines hold ``line`` — the narrowest of them, so a quote in a method
    names the method and not its class. A module or a file holds nothing here: they span the file."""
    spans = [
        (s.end_line - s.start_line, s.identity, s) for s in symbols
        if s.kind in ("Function", "Class") and s.start_line is not None and s.end_line is not None
        and s.start_line <= line <= s.end_line
    ]
    return min(spans, key=lambda span: span[:2])[2] if spans else None


def holders_of_grounds(
    places: Iterable[tuple[str, int]],
    symbols: Mapping[str, Sequence[LineSymbol]],
    whole: Mapping[str, LineSymbol],
) -> list[LineSymbol | None]:
    """Per placed quote, in order: the narrowest symbol holding it, else its file when the file is
    measured whole (``whole``), else None (KR-13)."""
    return [narrowest_holder(symbols.get(path, ()), line) or whole.get(path) for path, line in places]


def anchors_of_grounds(
    places: Iterable[tuple[str, int]],
    symbols: Mapping[str, Sequence[LineSymbol]],
    whole: Mapping[str, LineSymbol],
) -> GroundAnchors:
    """What each placed quote adds to the check: what holds it (`holders_of_grounds`) — and a quote
    nothing measured holds is counted (KR-13)."""
    found: dict[str, str] = {}
    unanchored = 0
    for holder in holders_of_grounds(places, symbols, whole):
        if holder is not None and holder.fingerprint:
            found[holder.identity] = holder.fingerprint
        else:
            unanchored += 1
    return GroundAnchors(fingerprints=found, unanchored=unanchored)


def with_grounds(check: CodeCheck, grounds: GroundAnchors) -> CodeCheck:
    """``check`` with the code its verdict's quotes lie in — a union: what the check held stays."""
    if not grounds.fingerprints:
        return check
    return replace(check, fingerprints=dict(sorted({**check.fingerprints, **grounds.fingerprints}.items())))


async def _ground_identities(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], verdict: ReviewedVerdict,
) -> GroundAnchors:
    """The code the verdict's placed quotes lie in on ``line`` (KR-13), read now — while the line still
    stands on the commit checked."""
    places = lined_grounds(verdict.answer)
    if not places:
        return GroundAnchors()
    symbols, whole = await _quoted_code(repo, project_id, line, sorted({path for path, _ in places}))
    return anchors_of_grounds(places, symbols, whole)


async def ground_holders(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], answer: Mapping[str, Any],
) -> list[LineSymbol | None]:
    """What holds each placed quote of ``answer`` on ``line`` as the line stands now, in the order of
    `lined_grounds` — the completion of a check the line left unread places them at its new commit
    (KR-14), and judges for itself whether that commit still holds them where the worker found them."""
    places = lined_grounds(answer)
    if not places:
        return []
    symbols, whole = await _quoted_code(repo, project_id, line, sorted({path for path, _ in places}))
    return holders_of_grounds(places, symbols, whole)


async def _quoted_code(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], paths: Sequence[str],
) -> tuple[dict[str, list[LineSymbol]], dict[str, LineSymbol]]:
    """Per quoted path, what its file holds on the line — and the file itself where it is measured whole.

    A path reaches its file through `file_scope`, the one road from a path to the graph (ADR-186), with
    the project's repository roots as the graph records them: the worker's path is relative to the
    checkout, the graph's to the project, and a name two repositories share resolves to nothing.
    """
    repo_id, branch = str(line.get("repo_id") or ""), str(line.get("name") or "")
    layers = await line_layers(repo, project_id=project_id, repo_id=repo_id, branch=branch)
    roots = [str(r["name"]) for r in await repo.query(REPO_SEGMENTS_CYPHER, pid=project_id) if r.get("name")]
    found = await entities_for_paths(repo, paths, project_id, layers, roots)
    identities = {path: [_identity(fqn, layers) for fqn in e.fqns] for path, e in found.items()}
    held = await symbols_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch,
        identities=sorted({i for ids in identities.values() for i in ids}), layers=layers,
    )
    whole = await _whole_files(repo, [i for i, s in held.items() if s.kind == "File"], layers)
    return _by_path(identities, held, whole)


def _by_path(
    identities: Mapping[str, Sequence[str]], held: Mapping[str, LineSymbol], whole: Collection[str],
) -> tuple[dict[str, list[LineSymbol]], dict[str, LineSymbol]]:
    """Per path, the symbols the line holds of it, and its file where that is measured whole."""
    return (
        {path: [held[i] for i in ids if i in held] for path, ids in identities.items()},
        {path: held[i] for path, ids in identities.items() for i in ids if i in whole},
    )


async def _whole_files(repo: Neo4jRepository, files: Sequence[str], layers: Sequence[str]) -> set[str]:
    """Which of the file identities ``files`` name a file measured whole in any of ``layers``."""
    if not files:
        return set()
    rows = await repo.query(WHOLE_FILES_CYPHER, fqns=[f"{layer}::{i}" for i in files for layer in layers])
    return {_identity(str(r["fqn"]), layers) for r in rows}


def _identity(fqn: str, layers: Sequence[str]) -> str:
    """An entity's identity off its FQN in whichever of ``layers`` holds it."""
    return next((entity_identity(fqn, layer) for layer in layers if fqn.startswith(f"{layer}::")), fqn)


@dataclass(frozen=True)
class _Captured:
    """What a code verdict was checked against, whether the line still stood on that commit, and how
    many of its placed quotes the check could not hold (KR-13)."""

    check: CodeCheck
    on_commit: bool
    grounds_unanchored: int = 0


async def _code_check(
    repo: Neo4jRepository,
    project_id: str,
    verdict: ReviewedVerdict,
    line: Mapping[str, Any],
    bound: Bound,
) -> _Captured:
    """What the verdict was checked against, and whether the line still stood on that commit.

    The code the entry is bound to on its own and the symbols the reviewer checked — or, when that
    is nothing, the files of the whole parts of the code the entry is bound to (R-KR-57): a verdict
    that named no code still leaves a position some change of the code can ask about again. And, with
    either, the code its quotes lie in (KR-13) — added after that choice, so a quoted symbol never
    stands in for the code the entry is bound to.
    """
    if verdict.fingerprints is not None:
        return _Captured(CodeCheck(
            commit=verdict.checked_sha, fingerprints=verdict.fingerprints, unresolved_names=verdict.unresolved,
        ), on_commit=True)
    if not verdict.checked_sha or line_checkout(line)[0] != verdict.checked_sha:
        # Where its quotes lie on the commit the line has left is not known either: counted.
        check = await _code_off_commit(repo, project_id, verdict, line, bound)
        return _Captured(check, on_commit=False, grounds_unanchored=len(lined_grounds(verdict.answer)))
    grounds = await _ground_identities(repo, project_id, line, verdict)
    check = await described_commit.signable_check(repo, project_id, line, with_grounds(await code_check_on_line(
        repo, project_id=project_id, repo_id=str(line.get("repo_id") or ""), branch=str(line.get("name") or ""),
        commit=verdict.checked_sha, text=_names_text(verdict),
        anchors=[entity_identity(fqn, project_id) for fqn in bound.fine if fqn], wide=bound.wide,
    ), grounds))
    return _Captured(check, on_commit=True, grounds_unanchored=grounds.unanchored)


async def _code_off_commit(
    repo: Neo4jRepository, project_id: str, verdict: ReviewedVerdict, line: Mapping[str, Any], bound: Bound,
) -> CodeCheck:
    """The check of a verdict whose line left the commit: which symbols it names is known, their code
    then is not — every one carries `UNKNOWN_FINGERPRINT`."""
    repo_id, branch = str(line.get("repo_id") or ""), str(line.get("name") or "")
    anchors = [entity_identity(fqn, project_id) for fqn in bound.fine if fqn]
    resolution = await resolve_names_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch,
        names=names_in_text(_names_text(verdict)),
    )
    identities = sorted({*anchors, *resolution.resolved.values()})
    if not identities and bound.wide:
        stand_in = await stand_in_code(
            repo, project_id=project_id, repo_id=repo_id, branch=branch, roots={"": list(bound.wide)},
        )
        identities = sorted(stand_in.get("", {}))
    return CodeCheck(
        commit=verdict.checked_sha,
        fingerprints=dict.fromkeys(identities, UNKNOWN_FINGERPRINT),
        unresolved_names=tuple(sorted({*resolution.unresolved, *resolution.ambiguous})),
    )


async def _lines(repo: Neo4jRepository, line_fqns: Collection[str]) -> dict[str, dict[str, Any]]:
    lines: dict[str, dict[str, Any]] = {}
    for line_fqn in sorted(line_fqns):
        rows = await repo.query(LINE_CYPHER, line=line_fqn)
        if rows:
            lines[line_fqn] = {**dict(rows[0]), "fqn": line_fqn}
    return lines


async def _entries_by_line(
    repo: Neo4jRepository, project_id: str, lines: Mapping[str, Mapping[str, Any]], verdicts: Iterable[ReviewedVerdict],
) -> dict[str, dict[str, tuple[EntryNow, Bound]]]:
    """:func:`entries_on_line` for each line of ``lines``, over the entries its verdicts name."""
    wanted = entries_by_line(lines, [(v.line_fqn, v.entry_fqn, v.other_entry_fqn) for v in verdicts])
    return {
        fqn: await entries_on_line(repo, ReviewLine.of_branch(project_id, lines[fqn]), e) for fqn, e in wanted.items()
    }


async def entries_on_line(
    repo: Neo4jRepository, line: ReviewLine, entry_fqns: Collection[str],
) -> dict[str, tuple[EntryNow, Bound]]:
    """The entries verdicts on one line are about, as that line reads them; review covers what delivery shows."""
    batches = address_batches(entry_fqns, STATEMENT_ROWS)
    if not batches:
        return {}
    params = (await line_text_scope(repo, line)).params()
    rows: list[dict[str, Any]] = []
    for batch in batches:
        rows.extend(await repo.query(ENTRIES_CYPHER, entries=batch, uid="", **params))
    return applier_entries(rows)


#: An answer recorded before KR-45 and not judged yet carries no `application`, and so stands in no entry of the index
#: the applier and the health read seek by: each start of graph-service gives it the "" every answer has carried since
#: (`complete_unstated_answers`). It finds them through every answer of the installation — an absent property is in
#: no index — once per start, a batch per statement.
UNSTATED_CYPHER = """
// claim-application:unstated
MATCH (r:ClaimReviewRequest)
WHERE r.status = $answered AND r.application IS NULL
WITH r LIMIT $batch
SET r.application = ''
RETURN count(r) AS stated
"""


async def complete_unstated_answers(repo: Neo4jRepository) -> int:
    """Give every answer without `application` the "" of one not judged yet; how many it gave.

    WHAT IT DOES NOT DO: judge or apply anything, or touch an answer that has a state; it is on no read path —
    graph-service runs it once per start (`main._complete_unstated_answers`). Idempotent: a second pass finds none.
    """
    stated = 0
    while True:
        rows = await repo.query(UNSTATED_CYPHER, answered=REQUEST_ANSWERED, batch=STATEMENT_ROWS)
        written = int(rows[0]["stated"]) if rows else 0
        stated += written
        if written < STATEMENT_ROWS:
            break
    # Said at zero too: a start that found none and a start that never ran this read alike otherwise.
    logger.info("Gave %d review answer(s) recorded without a state the \"\" of one not judged yet", stated)
    return stated


def verdicts_params(project_id: str, *, settled: Sequence[str], limit: int) -> dict[str, Any]:
    """What either read of a project's verdicts open to judgement is asked — but for the names, which only
    `NAMED_VERDICTS_CYPHER` reads (``$fqns``); ``settled`` — the states a newer verdict supersedes this one in."""
    return {
        "pid": project_id, "answered": REQUEST_ANSWERED, "states": list(_OPEN_STATES), "settled": list(settled),
        "limit": limit, "code": KNOWLEDGE_REVIEW_TASK_CODE,
    }


async def _verdicts(
    repo: Neo4jRepository, asked: Mapping[str, Any], fqns: Sequence[str] | None,
) -> list[dict[str, Any]]:
    """The project's verdicts open to judgement — every one (``None``: a pass) or the named. Two statements, chosen
    here: one taking either through a parameter cannot seek an index for both."""
    if fqns is None:
        return await repo.query(VERDICTS_CYPHER, **asked)
    return await repo.query(NAMED_VERDICTS_CYPHER, **asked, fqns=list(fqns))


async def capture_code_checks(
    repo: Neo4jRepository, *, project_id: str, request_fqns: Sequence[str],
) -> int:
    """Read the code of just-recorded code verdicts while their line stands on the commit checked.

    Called right after the answers are recorded; a verdict whose line has already moved records
    its symbols with an unknown fingerprint. A pair verdict checked no code and is left alone.
    Returns how many verdicts got their code.
    """
    if not request_fqns:
        return 0
    rows = await _verdicts(
        repo, verdicts_params(project_id, settled=[APPLICATION_APPLIED], limit=len(request_fqns)), request_fqns,
    )
    verdicts = [
        v for row in rows
        if (v := _verdict(row)) is not None and v.fingerprints is None
        and v.task == KNOWLEDGE_REVIEW_TASK_CODE and is_task_verdict(v.answer)
    ]
    if not verdicts:
        return 0
    lines = await _lines(repo, {v.line_fqn for v in verdicts})
    entries = await _entries_by_line(repo, project_id, lines, verdicts)
    captured = [
        _capture_row(verdict, await _code_check(
            repo, project_id, verdict, line,
            entries[verdict.line_fqn].get(verdict.entry_fqn, (None, NOTHING_BOUND))[1],
        ))
        for verdict in verdicts if (line := lines.get(verdict.line_fqn)) is not None
    ]
    if not captured:
        return 0
    written = await repo.query(CAPTURE_CYPHER, pid=project_id, answered=REQUEST_ANSWERED, rows=captured)
    return len(written)


def _capture_row(verdict: ReviewedVerdict, captured: _Captured) -> dict[str, Any]:
    """What the capture writes on a verdict's request (`CAPTURE_CYPHER`)."""
    return {
        "fqn": verdict.request_fqn,
        "fingerprints": json.dumps(dict(sorted(captured.check.fingerprints.items()))),
        "unresolved": json.dumps(list(captured.check.unresolved_names)),
        "on_line": json.dumps(captured.on_commit),
        "unanchored": captured.grounds_unanchored,
    }


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------


@dataclass
class _Settled:
    """The state each judged verdict ends in, written back to its request in one pass."""

    report: ApplicationReport = field(default_factory=ApplicationReport)
    rows: list[dict[str, Any]] = field(default_factory=list)

    def __call__(
        self, fqn: str, state: str, cause: str = "", *,
        deltas: Sequence[str] = (), mismatched: Sequence[str] = (),
    ) -> None:
        self.rows.append({
            # "" — the applier: since KR-32 no person applies a verdict.
            "fqn": fqn, "application": state, "cause": cause, "by": "",
            "deltas": list(deltas), "mismatched": list(mismatched),
        })
        self.report.states[fqn] = (state, cause)
        self.report.deltas.extend(deltas)


async def apply_answered_reviews(
    repo: Neo4jRepository,
    *,
    project_id: str,
    request_fqns: Sequence[str] | None = None,
    now: datetime | None = None,
    limit: int = APPLY_LIMIT,
) -> ApplicationReport:
    """Judge answered verdicts and apply those the run did not hold — every open one, or the named.

    A verdict the run held (its second opinion did not confirm it) is held, on every pass and on a
    pass that names it: there is no road that applies it (KR-32).
    """
    moment = now or datetime.now(UTC)
    rows = await _verdicts(
        repo, verdicts_params(project_id, settled=[APPLICATION_APPLIED, APPLICATION_MISMATCHED], limit=limit),
        request_fqns,
    )
    settle = _Settled()

    # The newest verdict per task and line counts; an older one is superseded by it.
    newest: dict[tuple[str, str, str, str, str], ReviewedVerdict] = {}
    for row in rows:
        verdict = _verdict(row)
        if verdict is None:
            settle(str(row["fqn"]), APPLICATION_REFUSED, "the stored answer is not a verdict")
            continue
        if not is_task_verdict(verdict.answer):
            settle(verdict.request_fqn, APPLICATION_REFUSED, CAUSE_OPEN_FORM)
            continue
        if int(row.get("newer_applied") or 0):
            settle(verdict.request_fqn, APPLICATION_SUPERSEDED, "a newer verdict on this task and line was applied")
            continue
        older = newest.get(verdict.key)
        if older is not None:
            loser, verdict = (older, verdict) if older.answered_at <= verdict.answered_at else (verdict, older)
            settle(loser.request_fqn, APPLICATION_SUPERSEDED, "a newer verdict on this task and line counts")
        newest[verdict.key] = verdict

    lines = await _lines(repo, {v.line_fqn for v in newest.values()})
    entries = await _entries_by_line(repo, project_id, lines, newest.values())

    for verdict in newest.values():
        if verdict.held_because:
            settle(verdict.request_fqn, APPLICATION_HELD, "; ".join(verdict.held_because))
            continue
        line = lines.get(verdict.line_fqn)
        if line is None or str(line.get("incarnation") or "1") != verdict.incarnation:
            settle(verdict.request_fqn, APPLICATION_REFUSED, "the line was deleted or reborn since the review")
            continue
        plan = await _plan(repo, project_id, verdict, line, entries[verdict.line_fqn])
        if not plan.ops:
            settle(verdict.request_fqn, plan.state, plan.cause)
            continue
        outcome = await apply_claim_delta(repo, line=ReviewLine.of_branch(project_id, line), ops=list(plan.ops))
        held = await settle_hold(repo, verdict, entries[verdict.line_fqn], line, outcome)
        _settle_delta(settle, verdict, plan, outcome, held)

    for start in range(0, len(settle.rows), STATEMENT_ROWS):
        await repo.query(
            STATE_CYPHER, pid=project_id, answered=REQUEST_ANSWERED, now=moment.isoformat(),
            rows=settle.rows[start:start + STATEMENT_ROWS],
        )
    report = settle.report
    if len(rows) >= limit:
        unjudged = await repo.query(
            OPEN_COUNT_CYPHER, pid=project_id, answered=REQUEST_ANSWERED, states=[""],
        )
        report.left = int(unjudged[0]["n"]) if unjudged else 0
    return report


async def _plan(
    repo: Neo4jRepository,
    project_id: str,
    verdict: ReviewedVerdict,
    line: Mapping[str, Any],
    entries: Mapping[str, tuple[EntryNow, Bound]],
) -> Plan:
    """The verdict's operations on the line, from what the line holds now."""
    if claim_revision_conflicts.is_conflict_pair(verdict.entry_fqn, verdict.other_entry_fqn):
        entry = entries.get(verdict.entry_fqn, (None, NOTHING_BOUND))[0]
        return claim_revision_conflicts.plan_verdict(verdict.answer, entry, verdict.reviewed_hash)
    if verdict.task == KNOWLEDGE_REVIEW_TASK_PAIR:
        hops = await visibility.reader_lines(
            repo, project_id=project_id, repo_id=str(line["repo_id"]), branch=str(line["name"]),
        )
        positions = await entry_positions(
            repo, sorted({verdict.entry_fqn, verdict.other_entry_fqn} - {""}), hops, narrow_in_store=False,
        )
        return plan_pair_verdict(
            verdict, project_id=project_id, incarnation=str(line.get("incarnation") or "1"),
            entries={fqn: now for fqn, (now, _bound) in entries.items()},
            positions={fqn: claim for fqn, (claim, _distance) in positions.items() if not claim.archived_at},
        )
    entry, bound = entries.get(verdict.entry_fqn, (None, NOTHING_BOUND))
    captured = await _code_check(repo, project_id, verdict, line, bound)
    return plan_code_verdict(verdict, entry=entry, check=captured.check)


def _settle_delta(settle: _Settled, verdict: ReviewedVerdict, plan: Plan, outcome: DeltaOutcome, held: str) -> None:
    """The state one verdict ends in after its delta: every one of its operations applied — ``held`` says what that
    did to a held entry (`claim_hold`) — or the first refusal among them, named."""
    applied = {a.entry_fqn: a for a in outcome.applied}
    refused = {r.entry_fqn: r for r in outcome.refused}
    mismatched = set(outcome.mismatched)
    done = [applied.get(op.entry_fqn) for op in plan.ops]
    if all(d is not None for d in done):
        bad = [d.claim_fqn for d in done if d is not None and d.claim_fqn in mismatched]
        for claim_fqn in bad:
            logger.error(
                "knowledge review: the position %s read back differs from what %s wrote (R-KR-24)",
                claim_fqn, verdict.request_fqn,
            )
        settle(
            verdict.request_fqn, APPLICATION_MISMATCHED if bad else APPLICATION_APPLIED,
            "the position read back is not what was written (R-KR-24)" if bad else held,
            deltas=[d.delta_fqn for d in done if d is not None], mismatched=bad,
        )
        return
    refusal = next((refused[op.entry_fqn] for op in plan.ops if op.entry_fqn in refused), None)
    reason = refusal.reason if refusal else ""
    if reason == REFUSED_ENTRY_CHANGED:
        settle(verdict.request_fqn, APPLICATION_STALE,
               "an entry was edited after the reviewer read it; the verdict is about another text (R-KR-23)")
    elif reason == REFUSED_CLAIM_CHANGED:
        settle(verdict.request_fqn, APPLICATION_SUPERSEDED,
               "the entry's position on this line changed after the reviewer read it")
    else:
        detail = f"{reason}: {refusal.detail}" if refusal and refusal.detail else reason
        settle(verdict.request_fqn, APPLICATION_REFUSED, detail or "the delta refused it")


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------

UNDONE_REQUEST_CYPHER = """
// claim-application:undone
MATCH (d:ClaimDelta {fqn: $delta_fqn})
WITH d WHERE coalesce(d.request_fqn, '') <> ''
MATCH (r:ClaimReviewRequest {fqn: d.request_fqn})
WHERE r.project_id = $pid AND r.application IN $applied
SET r.application = $undone, r.application_at = $now, r.applied_by = $actor
"""


_UNDO_REFUSALS = {
    "delta_unknown": "no journal row of this project has that name",
    "already_undone": "it was undone already",
    "an_undo_is_not_undone": (
        "an undo is not undone — the verdict it undid is closed; a new review of the entry gives a new one"
    ),
    "claim_changed_since": (
        "a later change to the same position stands on it — undo that one first, newest first"
    ),
    "claim_referenced": (
        "another entry's position now relates to the one it added — undo that relation first"
    ),
}


def undo_refusal_words(refused: str) -> str:
    """What an undo's refusal means for the person who asked; "" — it was not refused."""
    return _UNDO_REFUSALS.get(refused, refused) if refused else ""


async def undo_application(
    repo: Neo4jRepository, *, project_id: str, delta_fqn: str, actor: str,
    now: datetime | None = None,
) -> UndoOutcome:
    """Undo one applied delta for ``actor`` (R-KR-27); its verdict reads as undone, and nobody applies
    it again (KR-32) — a new review of the entry gives a new verdict."""
    outcome = await undo_claim_delta(repo, project_id=project_id, delta_fqn=delta_fqn, actor=actor)
    if not outcome.refused:
        await repo.query(
            UNDONE_REQUEST_CYPHER, delta_fqn=delta_fqn, pid=project_id,
            applied=[APPLICATION_APPLIED, APPLICATION_MISMATCHED], undone=APPLICATION_UNDONE,
            now=(now or datetime.now(UTC)).isoformat(), actor=actor,
        )
    return outcome

