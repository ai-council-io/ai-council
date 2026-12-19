"""Smoke legs 16zf/16zg (knowledge-review-leg.sh) go red when knowledge review is off, a save raises a
code check, a new entry is never compared with its neighbours, a verdict does not reach the reader, or
a checked entry is not reviewed on a line that moved past its code (KC-2.10, KC-2.19, KC-2.20, KC-2.27).

Requirements held: R-KR-37 (review ships switched on), R-KR-01 (a save is no reason to check an entry
against code; a new entry is compared with its neighbours once quiet), R-KR-30 (a line whose code
differs from code no review checked is told so, not reviewed — 10 710 such reviews on the stand
2026-10-07 before it held), R-KR-43 (the pair is raised by mechanics, not by the curator), R-KR-36
(without a worker the page says why), R-KR-02 (main's code moving under an entry raises its code task).

The REAL leg is ``source``-d under the smoke's ``set -euo pipefail``, with the REAL ``_bp_press`` and
``_bp_ended_well`` of review-lines-leg.sh, against three stand-ins for its transports:

* a scripted API — a stdlib HTTP server in this process. Its answers are built from the gateway's own
  response models (``KnowledgeReviewHealthReport`` with ``raised_by_reason``, ``ClaimDeltaPage``),
  every required field filled from the model, so a key
  the leg reads that the route does not emit fails here. The ``context-for-path`` answer is built by
  graph-service's own ``claim_delivery.claim_payload`` and ``attach_claims`` — the producer of what
  the hook reads;
* a stand-in ``docker`` whose temporal CLI lists schedules, takes triggers and lists the sweep's runs.
  A trigger tells the API, so a sweep and a dispatch move its state as the product's do: the third
  sweep (after the quiet window) raises the pair, and a dispatch answers it;
* a real git repository holding the fixture's ``main``, so the line the leg cuts is cut by git, and the
  move of ``main`` under U is a commit in its checkout.

## The cases

    healthy                         control — fourteen PASS, nothing else
    review off                      FAIL switched-on, nothing written
    a write refused                 FAIL entries-taken
    the branch pass failed          FAIL a-save-raises-no-code-check, nothing judged after it
    the sweep fails / never ends    FAIL a-save-raises-no-code-check
    a save raised a code check      FAIL a-save-raises-no-code-check, with the health row
    the line never built            FAIL other-line-built, the pair still judged, the line declared
    the read on the line refused    FAIL other-line-built, naming the read (KR-20)
    the first pass missed the line  the leg presses once more before it reads; PASS (KR-20)
    a review raised for the line    FAIL unchecked-is-not-reviewed-on-other-code, with how many
    no pair raised                  FAIL pair-raised; the other line's reader still judged
    the pair never answered         FAIL verdict-reached, naming the pair
    no worker, page says why        PASS says-why-it-waits + WARN; no verdict marker
    no worker, page silent          FAIL says-why-it-waits
    a verdict held                  FAIL applied-on-its-own, naming what holds it (KR-32: nothing
                                    applies a held verdict, and the leg's project names no second
                                    opinion)
    a verdict judged a moment late  the leg waits for it in the journal; PASS
    A still stands                  FAIL superseded-carries-the-reviewer-s-words
    B does not name A               FAIL superseded-carries-the-reviewer-s-words
    A superseded without words      FAIL superseded-carries-the-reviewer-s-words (KR-42: a verdict
                                    «replaces» carries `what`, so its words must reach the reader)
    U told verified there           FAIL other-code-reader-is-not-told-verified
    no docker                       WARN, nothing judged
    switched off                    SKIP, nothing asked
    a quiet window of 1 s           the pair's sweep waits it out after the last write
    the old base queued before the leg moved main
                                    PASS old-base-queued — the live shape once section 16zd commits
                                    on main first: the growth is measured from the writes, not across
                                    the leg's own sweep (the gate of 2026-10-14)
    S-4 with a checked entry:
      the analysis after the move failed, or main's move raised no code task
                                    FAIL main-moved-raises-a-code-task
      U's code task never answered  FAIL checked-on-main
      no review raised on the line cut from the new main
                                    FAIL other-code-is-raised
      that review never answered    FAIL other-code-is-reviewed
      the reader there still told main's verification
                                    FAIL other-code-is-reviewed
      no worker                     PASS main-moved-raises-a-code-task + WARN for the rest
      no host side of the fixture   WARN, nothing moved
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import textwrap
import threading
import time
import types
import typing
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE
from ai_council_shared.knowledge_review import HOLDS, OUTDATED, REPLACES, _code_problem, _pair_problem
from ai_council_shared.telemetry.render_report import DELIVERY_COUNT_FIELDS
from api_gateway.routes.review import AgentWorkQueueSchema, KnowledgeReviewSettingsSchema
from api_gateway.schemas.knowledge import KnowledgeItem
from api_gateway.schemas.knowledge_review import (
    ClaimDeltaPage,
    ClaimDeltaView,
    ClaimStateView,
    RequestedCalibrationResult,
    RequestedReviewsResult,
)
from api_gateway.schemas.project_data import (
    KnowledgeReviewCalibrationView,
    KnowledgeReviewHealthReport,
    KnowledgeReviewProjectHealthView,
)
from graph_service.domain.claim_delivery import attach_claims, claim_payload
from graph_service.domain.claim_measure import measured_check, plan_measure
from graph_service.domain.claim_review_queue import knowledge_review_queue
from graph_service.domain.claim_reviews import (
    CAUSE_DISMISSED,
    DEFAULT_CODE_QUIET_WINDOW,
    DEFAULT_QUIET_WINDOW,
    REASON_BORROWED,
    REASON_CODE_CAUGHT_UP,
    REASON_CODE_CHANGED,
    REASON_OLD_BASE,
    REASON_SIMILAR_ENTRY,
    REQUEST_LEASED,
    REQUEST_PENDING,
)
from graph_service.domain.claims import (
    UNKNOWN_FINGERPRINT,
    ClaimLabel,
    CodeCheck,
    LineSymbol,
    Provenance,
    ReaderClaim,
    Relation,
    StoredClaim,
)
from orchestrator_service.activities.claim_review_sweep import CLAIM_REVIEW_SWEEP_BUDGET_S
from orchestrator_service.config import Settings
from orchestrator_service.main import ROLLUP_KNOWLEDGE_ACCESS_SCHEDULE_ID
from pydantic import BaseModel

from tests.unit.test_hooks.file_context_route import render_answer

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "knowledge-review-leg.sh"
LINES_LEG = REPO / "scripts" / "internal" / "review-lines-leg.sh"
FIXTURE = REPO / "scripts" / "internal" / "smoke-fixture"
PID = "11111111-2222-3333-4444-555555555555"
REPO_ID = "66666666-7777-8888-9999-000000000000"
OTHER_LINE = "smoke/knowledge-review-other-code"
MAIN = f"{PID}::branch/{REPO_ID}/main"
#: The reviewer's words for «B replaces A», as the product writes them on the SUPERSEDES edge (KR-41).
AB_WORDS = "B says Item carries reorder_at and needs_restock, withdrawing what A said of on_hand."
OTHER = f"{PID}::branch/{REPO_ID}/{OTHER_LINE}"
CHECKED_LINE = "smoke/knowledge-review-checked-entry"
CHECKED = f"{PID}::branch/{REPO_ID}/{CHECKED_LINE}"
U_SYMBOL = "python_function/reporting.service.total_on_hand"
U_BAIT = "python_function/reporting.service.carry_bait"

MARKERS = [
    "knowledge-review[switched-on]",
    "knowledge-review[entries-taken]",
    "knowledge-review[other-line-built]",
    "knowledge-review[a-save-raises-no-code-check]",
    "knowledge-review[a-save-queues-no-old-base]",
    "knowledge-review[unchecked-is-not-reviewed-on-other-code]",
    "knowledge-review[pair-raised]",
    "knowledge-review[verdict-reached]",
    "knowledge-review[short-call-answered]",
    "knowledge-review[applied-on-its-own]",
    "knowledge-review[superseded-carries-the-reviewer-s-words]",
    "knowledge-review[other-code-reader-is-not-told-verified]",
    "knowledge-review[main-moved-raises-a-code-task]",
    "knowledge-review[a-code-task-waits-for-the-code-window]",
    "knowledge-review[old-base-queued]",
    "knowledge-review[a-person-asks-first]",
    "knowledge-review[asking-lifts-the-code-wait]",
    "knowledge-review[a-measurement-is-asked-for]",
    "knowledge-review[checked-on-main]",
    "knowledge-review[other-code-is-raised]",
    "knowledge-review[other-code-is-reviewed]",
    "knowledge-review[a-verdict-is-carried]",
    "knowledge-review[a-quote-is-placed]",
    # HK-D25: off the checked-entry road too, listed here so the last three keep their places.
    "knowledge-review[a-held-entry-goes-to-its-author-s-line]",
    "knowledge-review[what-agents-read-goes-first]",
    "knowledge-review[code-tasks-answered-by-the-agent]",
    "knowledge-review[a-decision-is-not-re-reviewed]",
]

#: The last marker, and one of the two off the checked-entry road: it runs whatever happened there,
#: because it closes U's code task on purpose and every step before it needs that task standing.
DECISION_MARKER = MARKERS[-1]
#: KR-12: the carry step needs only U checked on main — it runs whatever became of the checked line.
CARRY_MARKER = "knowledge-review[a-verdict-is-carried]"
#: KR-13: the step that reads where U's verdict on main placed its quotes — like the carry, it needs only
#: U checked on main. Listed after the carry so the checked-entry road (`MARKERS[:carry]`) stays that road.
QUOTE_MARKER = "knowledge-review[a-quote-is-placed]"
#: The other one off that road (KR-65): E's code task is the old base's, raised by the move of main
#: that opens the checked-entry road rather than by anything further along it.
ROUTE_MARKER = MARKERS[-2]
#: And the step before it (KR-9): what the hook showed whole weighs its standing request — U's code
#: task, raised by a move of main the step makes itself, as the decision step does.
READ_MARKER = MARKERS[-3]

#: The red line each marker prints, spelled out: the smoke marker gate reads coverage from a literal
#: `"FAIL <marker>` in this directory, and an f-string is invisible to it.
_RED = {
    "switched-on": "FAIL  knowledge-review[switched-on]",
    "entries-taken": "FAIL  knowledge-review[entries-taken]",
    "other-line-built": "FAIL  knowledge-review[other-line-built]",
    "a-save-raises-no-code-check": "FAIL  knowledge-review[a-save-raises-no-code-check]",
    "a-save-queues-no-old-base": "FAIL  knowledge-review[a-save-queues-no-old-base]",
    "unchecked-is-not-reviewed-on-other-code": "FAIL  knowledge-review[unchecked-is-not-reviewed-on-other-code]",
    "a-decision-is-not-re-reviewed": "FAIL  knowledge-review[a-decision-is-not-re-reviewed]",
    "pair-raised": "FAIL  knowledge-review[pair-raised]",
    "verdict-reached": "FAIL  knowledge-review[verdict-reached]",
    "says-why-it-waits": "FAIL  knowledge-review[says-why-it-waits]",
    "applied-on-its-own": "FAIL  knowledge-review[applied-on-its-own]",
    "superseded-carries-the-reviewer-s-words": "FAIL  knowledge-review[superseded-carries-the-reviewer-s-words]",
    "other-code-reader-is-not-told-verified": "FAIL  knowledge-review[other-code-reader-is-not-told-verified]",
    "main-moved-raises-a-code-task": "FAIL  knowledge-review[main-moved-raises-a-code-task]",
    "a-code-task-waits-for-the-code-window": "FAIL  knowledge-review[a-code-task-waits-for-the-code-window]",
    "old-base-queued": "FAIL  knowledge-review[old-base-queued]",
    "a-person-asks-first": "FAIL  knowledge-review[a-person-asks-first]",
    "asking-lifts-the-code-wait": "FAIL  knowledge-review[asking-lifts-the-code-wait]",
    "a-measurement-is-asked-for": "FAIL  knowledge-review[a-measurement-is-asked-for]",
    "checked-on-main": "FAIL  knowledge-review[checked-on-main]",
    "other-code-is-raised": "FAIL  knowledge-review[other-code-is-raised]",
    "other-code-is-reviewed": "FAIL  knowledge-review[other-code-is-reviewed]",
    "short-call-answered": "FAIL  knowledge-review[short-call-answered]",
    "code-tasks-answered-by-the-agent": "FAIL  knowledge-review[code-tasks-answered-by-the-agent]",
    "what-agents-read-goes-first": "FAIL  knowledge-review[what-agents-read-goes-first]",
    "a-verdict-is-carried": "FAIL  knowledge-review[a-verdict-is-carried]",
    "a-quote-is-placed": "FAIL  knowledge-review[a-quote-is-placed]",
    "a-held-entry-goes-to-its-author-s-line": "FAIL  knowledge-review[a-held-entry-goes-to-its-author-s-line]",
}

#: When the stand-in's store says a pair task was raised and answered: what the half «with a pair»
#: prints when it found no moment to judge (KR-66). Printed, never compared with a clock.
PAIR_RAISED_AT = "2026-11-23T10:57:01Z"
PAIR_ANSWERED_AT = "2026-11-23T10:57:40Z"

#: The commit subjects the leg's two moves of main leave in the fixture's checkout — what the stand-in
#: reads, as the product's analysis reads the checkout, to tell the carry's move from the others.
MOVE_UNDER_U = "total_on_hand says what it counts"
MOVE_AWAY = "carry_bait says what it counts"


# --- the gateway's shapes, every required field filled from the model -----------------------------

def _empty(annotation: Any) -> Any:  # noqa: ANN401 — any pydantic field type
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        return None if type(None) in args else _empty(args[0])
    if origin in (list, tuple, set):
        return []
    if origin is dict:
        return {}
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _shape(annotation)
    return {str: "", int: 0, float: 0.0, bool: False}.get(annotation)


def _shape(model: type[BaseModel], /, **values: Any) -> dict[str, Any]:  # noqa: ANN401
    """The model's JSON with every required field filled, then ``values`` over it."""
    filled = {
        name: _empty(info.annotation)
        for name, info in model.model_fields.items()
        if info.is_required() and name not in values
    }
    return model(**filled, **values).model_dump(mode="json")


def _stored(entry: str, line: str, *, kind: str = "code_description", review_run: str = "run-1") -> StoredClaim:
    return StoredClaim(
        fqn=f"{entry}::claim/{line.rsplit('/', 1)[-1]}", entry_fqn=entry, line_fqn=line, kind=kind,
        check=CodeCheck(commit="c0ffee1", fingerprints={U_SYMBOL: "fp-main"}), entry_hash="h", outdated=False,
        measured_at="", diverges_since="", divergence="", code_committed_at="",
        written_at="2026-10-07T12:00:00+00:00", archived_at="", archive_reason="",
        provenance=Provenance(review_run=review_run, model="claude-sonnet-5" if review_run else ""),
        state_hash="s", updated_at="2026-10-07T12:20:00+00:00",
    )


def _baseline(entry: str) -> StoredClaim:
    """The position detection 0 writes: the code the entry was written on, with no verdict."""
    return _stored(entry, MAIN, kind="", review_run="")


# --- the verdict a journal row carries, as the product writes it --------------------------------

#: A code task's answer as the worker's reader accepts it (`knowledge_review._code_problem`): it always
#: says whether the entry still holds. A journal row of a code verdict carries it whole
#: (`claim_application._review_fields`).
CODE_ANSWER: dict[str, Any] = {
    "task": "1", "outcome": "reviewed", "reason": "the code does what the entry says",
    "kind": "code_description", "still_holds": HOLDS, "divergence": "", "relation": "", "what": "", "grounds": [],
}
#: A pair task's answer: a relation, with `still_holds` left empty (`knowledge_review._pair_problem`).
PAIR_ANSWER: dict[str, Any] = {
    **CODE_ANSWER, "kind": "", "still_holds": "", "relation": REPLACES,
    "what": "B carries the reorder point A said items have none of",
}


def _measured_verdict() -> dict[str, Any]:
    """The verdict of a journal row of tier `measured` (KR-14) — an answer recorded after its line moved
    on, its check completed from git — written by graph-service's own `plan_measure`."""
    claim = replace(_stored("e", MAIN), check=CodeCheck(commit="c0ffee1", fingerprints={U_SYMBOL: UNKNOWN_FINGERPRINT}))
    symbol = LineSymbol(
        identity=U_SYMBOL, name="total_on_hand", kind="Function", file_path="reporting/service.py",
        start_line=1, end_line=9, fingerprint="fp-main",
    )
    op = plan_measure(claim, measured_check(claim.check, {U_SYMBOL: symbol}, changed=()),
                      to_sha="c0ffee2", request_fqn="r")
    assert not isinstance(op, str), op
    return dict(op.verdict)


# --- the scripted product ----------------------------------------------------------------------------

@dataclass
class Product:
    """What the scripted API answers, and what it remembers of what the leg did."""

    schedules: tuple[str, ...] = ("claim-review-sweep", "knowledge-review-dispatch", "mr-review-sweep")
    sweep_status: str = "COMPLETED"
    refuse_write: str = ""
    pass_failed: bool = False
    overlay_built: bool = True
    code_raised_on_save: int = 0
    #: KC-3.1: entries a sweep after the save queued as the old base (the product: none — main's code
    #: is older than them), and whether a sweep after main moved queues the entries no review checked.
    old_base_on_save: int = 0
    queue_old_base_on_main_move: bool = True
    #: Entries the pair's sweep — BEFORE this leg moves main — queued as the old base: the live shape
    #: when another section moved the fixture's main first (16zd's outlives step, 2026-10-14). Main's
    #: tip is then already newer than the entries, so no text is left for the leg's own sweep to
    #: queue: `OLD_BASE_SCOPE_CYPHER` raises each text once, whatever became of that request.
    old_base_before_the_move: int = 0
    #: The hourly sweep fires as the analysis after main moved ends — before the leg's own sweep —
    #: and raises what moved; the leg's sweep then finds it already raised (live 2026-10-09).
    hourly_sweep_at_analysis: bool = False
    #: The defect of 2026-10-07: the other line's differing code raises a review of an unchecked entry.
    raise_for_other_line: bool = False
    pairs: int = 1
    worker: bool = True
    worker_page_says: bool = True
    answer_pair: bool = True
    #: KR-32: the verdicts the project's second opinion held — "pair", "u-main", "u-line". A held
    #: verdict is a journal row with what holds it and no change; nothing applies it.
    held: tuple[str, ...] = ()
    ab_main: str = "replaced"
    #: How U reaches a reader on the other line: "unchecked" (the product's answer) or "verified".
    #: "verified-here" — told it holds on THIS line's code, which differs from any U was checked on.
    u_other: str = "unchecked"
    #: U's old-base code task answered and applied on main before the reader on the other line asked
    #: — the dispatch every two minutes took it (live 2026-10-24, 20:46:01Z). Then U rightly holds on
    #: other code there, and main's journal holds the answer.
    u_checked_before_reader: bool = False
    #: When the leg asked for U on the other line once its overlay was built — the reader step's read.
    other_read_at: list[float] = field(default_factory=list)
    #: (moment, branch) of every read through the hook's road (KR-20). A line pushed with its work on it
    #: is still at the tip it was first recorded at and nobody's work until somebody reads on it: a pass
    #: builds its overlay only after such a read (`other_built_at`, `checked_built_at`).
    line_reads: list[tuple[float, str]] = field(default_factory=list)
    #: The press after which the other line is in the graph: 1 — the pass the leg presses after the push;
    #: 2 — that pass joined one that listed the refs before the push, and the next one brings the line.
    other_recorded_by_pass: int = 1
    #: A line whose first read the hook's road refuses (503): the read stamps nothing (KR-20).
    refuse_first_read_on: str = ""
    #: KR-6: the gap the store holds between the commit a code task is about and the moment the task
    #: may be taken. The product writes the code window; 0 is the behaviour before KR-6, where a
    #: day's commits were a day's reviews of one entry.
    code_window_seconds: int = 21_600
    #: And whether a person asking for the entry made its task due at once (R-KR-53).
    asking_lifts_the_wait: bool = True
    #: Where the code task the person asked for stands when the leg reads its deadline: "pending";
    #: "answered" — taken outside the budget and answered before the read, as seen live 2026-10-27
    #: within the second of the ask; "none" — no task carries the ask.
    asked_task: str = "pending"
    #: S-4 with a checked entry (KC-2.27).
    analysis_status: str = "COMPLETED"
    raise_on_main_move: bool = True
    #: KR-64: whether the analysis after the move of main re-read `total_on_hand` — the store's
    #: fingerprint of it moves — and whether U's position on main holds the moved code's fingerprint
    #: under the commit before the move (a verdict recorded while that analysis was writing).
    analysis_rereads: bool = True
    u_position_took_moved_code: bool = False
    #: KR-66: the reason the sweep after the move of main writes on U's code task. A verdict recorded
    #: while that analysis was rewriting the line stands uncompared, and the next sweep raises it for
    #: whichever of the product's reasons holds then — not always `code_changed`.
    u_task_reason: str = REASON_CODE_CHANGED
    #: With `old_base_before_the_move`: the pair's dispatch did not take U's old-base task, and it waits
    #: on — until the next dispatch answers it (`u_old_base_answers_on_dispatch`), or for good.
    u_old_base_still_waits: bool = False
    u_old_base_answers_on_dispatch: bool = True
    #: The product's answer when U's old-base task still stands as main moves under U: the standing task
    #: asks about the moved code once it is taken, so the sweep after the move raises nothing new
    #: (`knowledge/note/89f4718a280b48d9916322dfe8a2b33d`). Off, the stand-in raises U's task anyway.
    standing_task_absorbs_the_move: bool = False
    #: KR-66: the dispatch that fires every two minutes, landing inside the pair's sweep — after how
    #: many of the leg's readings of the pairs waiting it answers `tick_answers` of them; 0 is before
    #: the leg read anything (live 2026-11-23). None: no tick, the pairs wait for the leg's own dispatch.
    tick_after_readings: int | None = None
    tick_answers: int = 1
    #: The same tick landing as the sweep ends — after every look the leg took while the sweep ran, and
    #: before one taken once it is over (the live shape: the sweep ran tens of seconds).
    tick_as_the_sweep_ends: bool = False
    #: The pairs are the last thing the sweep writes: no look taken while it ran finds them.
    pairs_raised_as_the_sweep_ends: bool = False
    #: Set when the leg first reads the pair's sweep as ended.
    pair_sweep_seen_ended: bool = False
    #: A store in which the pairs waiting are never the same twice — runs taking and returning them.
    pairs_never_settle: bool = False
    #: How often the leg has read the pairs waiting from the store.
    pair_readings: int = 0
    answer_u_main: bool = True
    checked_overlay_built: bool = True
    raise_on_checked_line: bool = True
    answer_u_line: bool = True
    #: How U reaches a reader on the checked line once reviewed there: "reviewed" (its own position
    #: there, the product's answer); "borrowed" (main's verification, marked as other code);
    #: "main-verified" (main's verification read as if checked there — the defect KC-2.20 closed);
    #: "line-unchecked" (a position there that names no code checked).
    u_checked: str = "reviewed"
    #: R-KR-58: what the store answers once U's position on main is made a decision. "held" — no
    #: code task waits and the standing one was closed with its cause (the product's answer);
    #: "still-waiting" — a code task is still due for it; "not-closed" — the standing one was
    #: left pending with no cause; "reader-told-holding" — the reader gets the description's
    #: wording instead of the decision's.
    decision: str = "held"
    #: Set when the leg plants the decision; before it, the task the second move raised stands.
    decision_planted: bool = False
    #: How a person's request for a review now is answered (R-KR-53): "marked" — U's open request
    #: is marked; "missing" — no such route (404); "unmarked" — U named back as not waiting.
    ask: str = "marked"
    #: Whether the settings page counts what a person asked for.
    settings_count_asked: bool = True
    #: The measurement the health page runs (R-KR-20): "" — none. How asking for it is answered:
    #: "asked" — the running set is marked; "missing" — no such route (404); "claims-a-set" — names a
    #: set the page does not run. Whether the page then says the set was asked for.
    running_set: str = ""
    measure: str = "asked"
    page_says_asked: bool = True
    measurement_asked_at: str = ""
    asked: list[str] = field(default_factory=list)
    analysed_at: list[float] = field(default_factory=list)
    #: One per analysis the leg ASKED for; `analysed_at` holds only the first one it saw finish.
    analyses_asked: list[float] = field(default_factory=list)
    dispatched_at: list[float] = field(default_factory=list)
    passed_at: list[float] = field(default_factory=list)
    applied_at: dict[str, float] = field(default_factory=dict)
    entries: dict[str, str] = field(default_factory=dict)
    written_at: list[float] = field(default_factory=list)
    #: BR-3.1: the entries whose writer reported the tree it wrote them on (`POST …/knowledge-tree`, the
    #: road of the `knowledge-tree` hook, R-KR-55). Only those have a point when the branch pass runs.
    readings: list[str] = field(default_factory=list)
    swept_at: list[float] = field(default_factory=list)
    dispatches: int = 0
    #: (line, request) a person applied.
    #: KR-65: which of the review's two tiers each verdict says answered it. A PAIR task is the short
    #: call's; a CODE task — E's, and U's, A's and B's — the agent's. `answer_e` False is a run where E's
    #: code task never came back.
    pair_tier: str = "short"
    e_tier: str = "agent"
    code_tier: str = "agent"
    answer_e: bool = True
    #: How the pair task «B replaces A» ended, when not answered: "" — answered (the product's usual
    #: road); "dismissed" — closed at its lease because A's own code task was answered "outdated" first
    #: (R-KR-49, `CAUSE_DISMISSED`; the live run A №1 of KR-64), A's and B's code answers standing in the
    #: journal instead; "other" — closed for another cause, which the leg does not excuse.
    pair_closed: str = ""
    pair_reads_before_closure: int = 0
    #: E's first answer applied on its own — no second opinion configured, the shipped default — and
    #: the rows the journal holds after it, oldest first. `measured`: main moved under the answer
    #: before it was recorded, and the sweep completed its check from git (KR-14; live 2026-10-24, the
    #: agent answered at 18:03:45Z and the completion came at 18:05:00Z). `short` / `agent`: a later
    #: code task about E, asked on the position that answer rewrote with the code it quoted (KR-13).
    #: Empty: that first answer alone.
    e_journal: tuple[str, ...] = ()
    #: The relation the short call found between E and U in their pair task, answered BEFORE E's code
    #: task (live 2026-10-24: pairs at 18:02Z, E's code task at 18:03Z). "" — alongside, which marks
    #: nothing: the fixture's own answer, E and U being about different methods. A relation marks E,
    #: on the road E's code answer takes.
    e_pair: str = ""
    applied: list[tuple[str, str]] = field(default_factory=list)
    #: The pair's verdict is judged a moment after it is answered — the 0.37 s window the live gate
    #: read on 2026-10-22 — so the first journal read does not list it yet.
    judged_late: bool = False
    #: (line, request) the product applied on its own: since KR-32 every verdict nothing held.
    applied_on_its_own: list[tuple[str, str]] = field(default_factory=list)
    listed_unjudged: bool = False
    #: Every entry a person named in a request for review.
    named_for_review: list[str] = field(default_factory=list)
    #: The deliveries the hook's road recorded (a reader that sent a session), the render reports the
    #: hook posted, and when the access aggregate was rolled up.
    delivery_ids: list[str] = field(default_factory=list)
    rendered: list[tuple[float, dict[str, Any]]] = field(default_factory=list)
    rolled_up_at: list[float] = field(default_factory=list)
    #: One hop of KR-9 broken, or "" — the product: "lost" — the rollup never folds the render report
    #: into the aggregate; "unweighed" — the sweep writes no weight on a standing request;
    #: "named-weighs" — an entry reported by name weighs like one shown whole; "page-silent" — the
    #: settings page counts nothing read among what waits. And KR-27, what the same page says of what
    #: waits by kind: "kinds-not-said" — a gateway or a server older than the counts; "all-code" — pairs
    #: counted as code tasks; "all-pairs" — code tasks counted as pairs; "kinds-off" — the two do not
    #: add up to what waits, a second rule beside the health's; "pairs-short" — one pair that waits is
    #: counted as a code task, which «at least one pair» cannot see while another waits (KR-66).
    read_defect: str = ""
    #: KR-12: what the sweep after the move of `carry_bait` does with U's verdict. "carried" — the
    #: product: one journal row of tier carry, U verified on the new commit; "not-carried" — the sweep
    #: raised the shift and nobody carried it; "wrong-commit" — the carry's row leaves U verified on the
    #: commit before the move; "model-asked" — not carried, and the model answered about U's code;
    #: "held-out" — the shift was one held out for the model; "bait-read" — U's verdict named
    #: carry_bait as code it read; "nothing-read" — it named none.
    carry: str = "carried"
    #: KR-13: what the store holds of U's answered verdict on main. "placed" — the product: two quotes
    #: of code, both placed, none the check could not hold; "unplaced" — a worker older than KR-13,
    #: no quote says where it lies; "uncounted" — a graph-service older than KR-13, the capture wrote no
    #: count; "none-quoted" — the verdict rests on the entry alone.
    quotes: str = "placed"
    #: HK-D25: what the product does with H, the entry written held by the table with the other line as its
    #: author's line. "placed" — the product: main answers «no» and H stays held; the review then asks the
    #: author's line, which answers «yes», and H stands there released and off main, handed to its reader.
    #: Each other value is one broken hop
    #: (`test_the_knowledge_review_leg_sees_a_held_entry_left_off_its_author_s_line`).
    held_entry: str = "placed"
    #: The fixture's checkout, read at each analysis the leg asks for, as the product's analysis reads it.
    lines_repo: Path | None = None
    #: (moment, subject of main's last commit) of each analysis the leg asked for.
    moves: list[tuple[float, str]] = field(default_factory=list)
    #: The commit the move of `carry_bait` left — where a carried verdict stands.
    carry_sha: str = ""
    #: The commit the first move of main under U left — what U's code task on main is checked on.
    under_u_sha: str = ""
    calls: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def quotes_answer(self, ask: str) -> int:
        """What the store holds of U's verdict on main for the KR-13 step (`quotes`)."""
        quoted = 0 if self.quotes == "none-quoted" else 2
        if ask == "quoted":
            return quoted
        if ask == "placed":
            return 0 if self.quotes == "unplaced" else quoted
        return -1 if self.quotes == "uncounted" else 0

    def fqn(self, letter: str) -> str:
        return next((f for f, t in self.entries.items() if t.startswith(f"Smoke knowledge review {letter} ")), "")

    # -- what the sweeps raised --

    def other_raised(self) -> bool:
        return len(self.swept_at) >= 2 and self.raise_for_other_line and self.other_built_at() is not None

    def read_after(self, line: str, since: float | None) -> float | None:
        """The first read on ``line`` after ``since`` — a read before the line is in the graph stamps nothing."""
        return self._after([at for at, name in self.line_reads if name == line], since)

    def other_built_at(self) -> float | None:
        """When a pass built the other line's overlay (KR-20): the first pass after a read on the line once a
        pass had recorded it. None while nobody has read on it — the product builds no overlay nobody asked
        for — or when the overlay is never built at all."""
        if not self.overlay_built or len(self.passed_at) < self.other_recorded_by_pass:
            return None
        recorded = self.passed_at[self.other_recorded_by_pass - 1]
        return self._after(self.passed_at, self.read_after(OTHER_LINE, recorded))

    def checked_built_at(self) -> float | None:
        """When a pass built the checked line's overlay: the first pass after a read on it once the pass after
        U's verdict on main had recorded it (KR-20)."""
        if not self.checked_overlay_built:
            return None
        return self._after(self.passed_at, self.read_after(CHECKED_LINE, self.checked_pass_at()))

    def pair_raised(self) -> bool:
        return len(self.swept_at) >= 3 and self.pairs > 0

    def _after(self, moments: list[float], since: float | None) -> float | None:
        """The first of ``moments`` after ``since``, or None."""
        if since is None:
            return None
        return next((t for t in moments if t > since), None)

    def moved_sweep_at(self) -> float | None:
        """When the first sweep after main moved ran — the hourly one, if it beat the leg's."""
        if not self.analysed_at:
            return None
        if self.hourly_sweep_at_analysis:
            return self.analysed_at[0]
        return self._after(self.swept_at, self.analysed_at[0])

    def moved_at(self, subject: str) -> list[float]:
        """When the leg asked for an analysis after a move of main with ``subject``."""
        return [at for at, said in self.moves if said == subject]

    def carried_at(self) -> float | None:
        """When the sweep after the move of `carry_bait` carried U's verdict — None if it did not."""
        if self.carry not in ("carried", "wrong-commit") or not self.moved_at(MOVE_AWAY):
            return None
        return self._after(self.swept_at, self.moved_at(MOVE_AWAY)[0])

    def stored_read(self) -> list[str]:
        """What U's verdict on main read, as the store holds it (`checked_symbols`)."""
        return {"bait-read": [U_SYMBOL, U_BAIT], "nothing-read": []}.get(self.carry, [U_SYMBOL])

    def code_task_at(self) -> float | None:
        """When a sweep after main moved raised U's code task — none when U's old-base task still stood as
        main moved and the product lets it answer the moved code (`standing_task_absorbs_the_move`)."""
        if not self.raise_on_main_move:
            return None
        moved = self.moved_at(MOVE_UNDER_U)
        if self.standing_task_absorbs_the_move and moved and self.u_old_base_standing(moved[0]):
            return None
        return self.moved_sweep_at()

    def store_text(self, ask: str, entry: str) -> list[str]:
        """The rows the store answers a read the red of `main-moved-raises-a-code-task` prints (KR-64),
        as cypher-shell prints them: a string quoted, no row at all for an empty result."""
        moved = (bool(self.moved_at(MOVE_UNDER_U)) and self.analysis_status == "COMPLETED"
                 and self.analysis_rereads)
        if ask == "on-hand-fingerprint":
            return [json.dumps("fp-moved" if moved else "fp-main")]
        if ask == "pairs-waiting":
            waiting = self.pairs_waiting()
            self.pair_readings += 1
            # One row whatever waits: the statement aggregates.
            return [json.dumps(f"{len(waiting)} {','.join(waiting)}")]
        if ask == "pairs-of":
            return [json.dumps(row) for row in self.pair_rows()]
        if ask == "pair-tasks-of":
            # cypher-shell prints a string in UTF-8 as it is stored — the cause's dash too (measured
            # 2026-11-24: RETURN "a — b" prints "a — b"), never as an escape.
            rows = self.pair_task_rows() if entry == self.fqn("B") else []
            return [json.dumps(row, ensure_ascii=False) for row in rows]
        if entry != self.fqn("U"):
            return []
        if ask == "position-of":
            held = "fp-moved" if self.u_position_took_moved_code else "fp-main"
            return [json.dumps(f'code_description {{"{U_SYMBOL}": "{held}"}} at c0ffee1')]
        if ask == "code-tasks-of":
            return [json.dumps(task) for task in self.u_code_tasks_standing()]
        old_base = "pending" if self.u_old_base_standing() else "answered"
        rows = [json.dumps(f"code {old_base} [{REASON_OLD_BASE}] raised 2026-11-23T06:14:21Z")] \
            if self.old_base_before_the_move else []
        if self.code_task_at() is not None:
            rows.append(json.dumps(f"code pending [{self.u_task_reason}] raised 2026-11-23T06:15:21Z"))
        return rows

    def u_old_base_request(self) -> str:
        return f"{PID}::claim-review/old-base-u"

    def u_old_base_answered_at(self) -> float | None:
        """When U's old-base task that waited past the pair's dispatch was answered: by the next dispatch
        the leg triggers, with a worker — the pair's own (the first) did not take it."""
        if not (self.worker and self.u_old_base_answers_on_dispatch) or len(self.dispatched_at) < 2:  # noqa: PLR2004
            return None
        return self.dispatched_at[1]

    def u_old_base_standing(self, at: float | None = None) -> bool:
        """Whether U's old-base task stands at ``at`` (now when None)."""
        if not (self.old_base_before_the_move and self.u_old_base_still_waits):
            return False
        answered = self.u_old_base_answered_at()
        return answered is None or (at is not None and answered > at)

    def u_code_tasks_standing(self) -> list[str]:
        """U's code tasks on main that wait, each with the reasons the sweep wrote on it — the row
        `_KR_CODE_TASKS_OF` returns."""
        tasks = []
        if self.u_old_base_standing():
            tasks.append(f"{self.u_old_base_request()} [{REASON_OLD_BASE}]")
        if self.code_task_at() is not None and not self.u_main_answered():
            tasks.append(f"{self.u_main_request()} [{self.u_task_reason}]")
        return tasks

    def pair_requests(self) -> list[str]:
        """Every pair task the pair's sweep has raised by this moment."""
        if not self.pair_raised() or (self.pairs_raised_as_the_sweep_ends and not self.pair_sweep_seen_ended):
            return []
        return [self.pair_request(), self.e_pair_request()][: self.pairs]

    def pairs_waiting(self) -> list[str]:
        """The pair tasks the store holds waiting at this moment: raised, and answered neither by a
        tick inside the sweep that raised them nor by the leg's own dispatch."""
        requests = self.pair_requests()
        if self.answered():
            return []
        if self.pairs_never_settle:
            return requests[self.pair_readings % 2:]
        ticked = (self.tick_as_the_sweep_ends and self.pair_sweep_seen_ended) or (
            self.tick_after_readings is not None and self.pair_readings >= self.tick_after_readings
        )
        return requests[self.tick_answers if ticked else 0:]

    def pair_rows(self) -> list[str]:
        """Every pair task with its status and when it was raised and answered — the row `_KR_PAIRS_OF`
        returns."""
        waiting = self.pairs_waiting()
        return [
            f"pending raised {PAIR_RAISED_AT} answered not yet" if request in waiting
            else f"answered raised {PAIR_RAISED_AT} answered {PAIR_ANSWERED_AT}"
            for request in self.pair_requests()
        ]

    def pair_task_rows(self) -> list[str]:
        """B's pair tasks as `_KR_PAIR_TASKS_OF` prints them: the other entry, the request, its status, when
        it ended and its cause."""
        if not self.pair_raised():
            return []
        if self.pair_reads_before_closure:
            self.pair_reads_before_closure -= 1
            return [f"{self.fqn('A')} ~ {self.pair_request()} ~ pending ~ {PAIR_RAISED_AT} ~ "]
        if not self.pair_closed:
            ended = "answered" if self.answered() and self.answer_pair else "pending"
            return [f"{self.fqn('A')} ~ {self.pair_request()} ~ {ended} ~ {PAIR_ANSWERED_AT} ~ "]
        cause = CAUSE_DISMISSED if self.pair_closed == "dismissed" else "the other entry of the pair is gone"
        return [f"{self.fqn('A')} ~ {self.pair_request()} ~ obsolete ~ 2026-11-23T11:05:01Z ~ {cause}"]

    def ab_code_requests(self) -> list[tuple[str, str]]:
        """(request, entry) of A's and B's own code tasks answered on main — the journal's road for them
        when the pair was closed at its lease."""
        return [(f"{PID}::claim-review/code-a", self.fqn("A")), (f"{PID}::claim-review/code-b", self.fqn("B"))]

    def u_main_request(self) -> str:
        return f"{PID}::claim-review/code-u-main"

    def u_line_request(self) -> str:
        return f"{PID}::claim-review/code-u-checked"

    def e_request(self) -> str:
        """E's code task — the old base's, raised once main's tip passed the entries."""
        return f"{PID}::claim-review/old-base-e"

    def e_answered(self) -> bool:
        if not (self.worker and self.answer_e):
            return False
        return self._after(self.dispatched_at, self.moved_sweep_at()) is not None

    # -- H, held by HK-D25's table (`claim_hold`, `claim_author_lines`) --

    def h_base_at(self) -> float | None:
        """When main answered H's old-base task: the dispatch after the sweep that saw main move, as E's."""
        if not self.worker or self.held_entry == "not-held":
            return None
        return self._after(self.dispatched_at, self.moved_sweep_at())

    def h_line_raised_at(self) -> float | None:
        """When a sweep raised H's task on its author's line: the first after main said «no» and somebody
        read on that line since (KR-20). None for a product without the step, or when main said «yes»."""
        base = self.h_base_at()
        if base is None or self.held_entry in ("never-raised", "base-holds"):
            return None
        if self.held_entry == "placed-early":
            # The line still served from an earlier read: the next sweep after main's answer asks it (live
            # 2026-12-09 — the author's line answered before the leg's step began).
            return self._after(self.swept_at, base)
        return self._after(self.swept_at, self.read_after(OTHER_LINE, base))

    def h_line_at(self) -> float | None:
        """When the author's line answered H's task there: the dispatch after the sweep that raised it."""
        raised = self.h_line_raised_at()
        return None if raised is None else self._after(self.dispatched_at, raised)

    def h_rows(self, branch: str) -> list[dict[str, Any]]:
        """H's journal rows on ``branch``: main's answer, then its author's line's, each applied on its own."""
        rows = []
        for line, line_fqn, at, holds in (
            ("main", MAIN, self.h_base_at(), HOLDS if self.held_entry == "base-holds" else OUTDATED),
            (OTHER_LINE, OTHER, self.h_line_at(), HOLDS),
        ):
            if branch != line or at is None:
                continue
            rows.append(_shape(
                ClaimDeltaView, fqn=f"{PID}::claim-delta/h-{line.rsplit('/', 1)[-1]}", op="change",
                entry_fqn=self.fqn("H"), line_fqn=line_fqn, repo_id=REPO_ID, branch=line,
                request_fqn=f"{PID}::claim-review/old-base-h-{line.rsplit('/', 1)[-1]}",
                after=_shape(ClaimStateView, verified_commit="c0ffee4"),
                applied_at=datetime.fromtimestamp(at, UTC).isoformat(), applied_by=None, tier=self.code_tier,
                verdict={**CODE_ANSWER, "still_holds": holds, "reason": f"total_on_hand as {line} has it"},
            ))
        return rows

    def h_entry(self) -> dict[str, Any]:
        """H as `GET …/knowledge/{fqn}` answers it: held until a line holds it, on that line once it does."""
        held, branches = "the smoke holds it until its branch is established", ["main"]
        if self.h_base_at() is not None and self.held_entry in ("base-holds", "base-releases"):
            held = ""
        if self.h_line_at() is not None:
            held = held if self.held_entry == "still-held" else ""
            branches = branches if self.held_entry == "not-moved" else [OTHER_LINE]
        return _shape(KnowledgeItem, fqn=self.fqn("H"), title=self.entries[self.fqn("H")], type="note",
                      held_reason=held or None, branches=branches, held_author_lines=[OTHER_LINE])

    def h_delivered(self, path: str, branch: str) -> list[dict[str, Any]]:
        """H in a reader's answer: on its author's line once placed there — never while held."""
        placed = self.held_entry in ("placed", "placed-early") and self.h_line_at() is not None
        if path != "reporting/service.py" or branch != OTHER_LINE or not placed:
            return []
        return [{"fqn": self.fqn("H"), "title": self.entries[self.fqn("H")], "content": "the body of H"}]

    def checked_pass_at(self) -> float | None:
        """When a branch pass after U's verdict was applied on main recorded the checked line."""
        return self._after(self.passed_at, self.applied_at.get(self.u_main_request()))

    def borrowed_task_at(self) -> float | None:
        """When a sweep after the checked line was built raised U's review there — the line served because
        somebody reads on it (KR-20)."""
        if not self.raise_on_checked_line:
            return None
        return self._after(self.swept_at, self.checked_built_at())

    def raised_by_reason(self) -> dict[str, int]:
        raised = {
            REASON_CODE_CHANGED: self.code_raised_on_save if len(self.swept_at) >= 2 else 0,
            REASON_BORROWED: (1 if self.other_raised() else 0) + (1 if self.borrowed_task_at() is not None else 0),
            REASON_SIMILAR_ENTRY: self.pairs if self.pair_raised() else 0,
            REASON_OLD_BASE: (self.old_base_on_save if len(self.swept_at) >= 2 else 0)
            + (self.old_base_before_the_move if len(self.swept_at) >= 3 else 0)
            + (1 if self.queue_old_base_on_main_move and self.moved_sweep_at() is not None else 0),
        }
        if self.code_task_at() is not None:
            raised[self.u_task_reason] = raised.get(self.u_task_reason, 0) + 1
        return {reason: n for reason, n in raised.items() if n}

    def u_main_answered(self) -> bool:
        dispatched = self._after(self.dispatched_at, self.code_task_at())
        return self.worker and self.answer_u_main and dispatched is not None

    def u_line_answered(self) -> bool:
        dispatched = self._after(self.dispatched_at, self.borrowed_task_at())
        return self.worker and self.answer_u_line and dispatched is not None

    def answered(self) -> bool:
        return bool(self.dispatches) and self.worker

    # -- the routes --

    def health(self) -> dict[str, Any]:
        state = "waiting_for_worker" if self.dispatches and not self.worker else "working"
        waiting = 0 if self.answered() else sum(self.raised_by_reason().values())
        calibration = _shape(
            KnowledgeReviewCalibrationView, state="running", fqn=self.running_set, probes=282,
            requested_at=self.measurement_asked_at if self.page_says_asked else "",
        ) if self.running_set else None
        row = _shape(
            KnowledgeReviewProjectHealthView, project_id=PID, state=state, waiting=waiting,
            raised_by_reason=self.raised_by_reason(), calibration=calibration,
            state_reason=("OutOfBandUnreached: no agent-job-worker took run_knowledge_review within 60 s"
                          if state == "waiting_for_worker" and self.worker_page_says else ""),
        )
        return _shape(KnowledgeReviewHealthReport, projects=[row])

    def pair_request(self) -> str:
        """The pair's one request: about the newer entry B, as the stand raised it (2026-10-07)."""
        return f"{PID}::claim-review/pair-{self.fqn('B').rsplit('/', 1)[-1]}"

    def verdicts(self, branch: str) -> list[str]:
        if not self.answered():
            return []
        if branch == "main" and self.pair_raised() and self.answer_pair and not self.pair_closed:
            return [self.fqn("B")]
        return []

    def _open(self, branch: str) -> list[tuple[str, str, str, str]]:
        """(request, entry, line fqn, tier) of each answered verdict on ``branch`` nothing applied yet:
        the product's own applier takes each the moment it is judged (`_judge`), unless it is held."""
        rows = [(self.pair_request(), entry, MAIN, self.pair_tier) for entry in self.verdicts(branch)]
        if branch == "main" and self.pair_closed and self.answered() and self.pair_raised():
            rows += [(request, entry, MAIN, self.code_tier) for request, entry in self.ab_code_requests()]
        if branch == "main" and self.u_main_answered() and self.u_checked_before_reader:
            self._apply_on_its_own(branch, self.u_main_request())
        elif branch == "main" and self.u_main_answered():
            rows.append((self.u_main_request(), self.fqn("U"), MAIN, self.code_tier))
        if branch == CHECKED_LINE and self.u_line_answered():
            rows.append((self.u_line_request(), self.fqn("U"), CHECKED, self.code_tier))
        return [row for row in rows if (branch, row[0]) not in self.applied]

    def _checked_sha(self, request: str) -> str:
        """The commit a verdict was checked on, as its journal row names it: U's code
        task on main is about the commit the move under U made; a pair checks no code."""
        if request == self.u_main_request():
            return self.under_u_sha
        return {self.u_line_request(): "c0ffee3", self.e_request(): "c0ffee2"}.get(request, "")

    def _apply_on_its_own(self, branch: str, request: str) -> None:
        """A verdict that applied itself the moment it was recorded — the shipped default, with no
        second opinion configured — as it did for U's verdicts in the live run of 2026-10-24."""
        if (branch, request) not in self.applied:
            self.applied.append((branch, request))
            self.applied_on_its_own.append((branch, request))
            self.applied_at.setdefault(request, time.time())

    def e_pair_request(self) -> str:
        return f"{PID}::claim-review/pair-e-u"

    def _answered_at(self, request: str) -> str:
        """When E's tasks were answered (the pair's first); "" for the rest, which nothing orders."""
        return {self.e_pair_request(): "2026-10-24T18:01:45+00:00",
                self.e_request(): "2026-10-24T18:03:45+00:00"}.get(request, "")

    def _held_as(self, request: str) -> str:
        """The name `held` gives this request's verdict."""
        return {self.pair_request(): "pair", self.u_main_request(): "u-main",
                self.u_line_request(): "u-line"}.get(request, "")

    def _judge(self, branch: str) -> list[tuple[str, str, str, str]]:
        """The product's applier over what stands answered on ``branch``: each verdict applies itself
        (KR-32: nobody applies one) unless its second opinion held it, and the pair's — with
        `judged_late` — only from the second read on. Returns the held ones."""
        held = []
        for request, entry, line, tier in self._open(branch):
            if self._held_as(request) in self.held:
                held.append((request, entry, line, tier))
            elif self.judged_late and request == self.pair_request() and not self.listed_unjudged:
                self.listed_unjudged = True
            else:
                self._apply_on_its_own(branch, request)
        return held

    def journal(self, branch: str, entry_fqn: str = "") -> dict[str, Any]:
        """As the stand journals the verdicts it applied — a pair's on both entries it marks — and the
        ones it held: a row with what holds it and no change (KR-32).

        ``entry_fqn`` narrows it exactly as the route does (`list_claim_deltas`): the leg reads one
        entry's own rows, and a fake that ignored the filter would hand it another entry's tier."""
        held = self._judge(branch)
        rows = []
        for on, request in self.applied:
            if on != branch:
                continue
            # A pair's verdict marks BOTH its entries, as `plan_pair_verdict` does: one operation
            # over the replacing entry's position and one over the replaced one's. A fake that
            # journalled only one of them would hand the leg another entry's row for B.
            pair = request == self.pair_request()
            own = dict(self.ab_code_requests())
            marked = [self.fqn("A"), self.fqn("B")] if pair else [own.get(request) or self.fqn("U")]
            line = CHECKED if on == CHECKED_LINE else MAIN
            at = "2026-10-07T12:30:00+00:00"
            for entry in marked:
                rows.append(_shape(
                    ClaimDeltaView, fqn=f"{request}::delta::{entry}", op="change", entry_fqn=entry,
                    line_fqn=line, repo_id=REPO_ID, branch=on, request_fqn=request,
                    after=_shape(ClaimStateView, verified_commit=self._checked_sha(request)),
                    applied_at=at, applied_by=None, tier=self.pair_tier if pair else self.code_tier,
                    verdict=PAIR_ANSWER if pair else CODE_ANSWER,
                ))
        for request, entry, line, tier in held:
            # As `claim_journal._held_row` writes it: the request's own address, at its answer.
            rows.append(_shape(
                ClaimDeltaView, fqn=request, op="held", entry_fqn=entry, line_fqn=line, repo_id=REPO_ID,
                branch=branch, request_fqn=request, applied_at="2026-10-07T12:30:00+00:00", applied_by=None,
                tier=tier, verdict=PAIR_ANSWER if request == self.pair_request() else CODE_ANSWER,
                held_because=["the second opinion disagreed — claude-opus-5-5: still_holds no"],
            ))
        if branch == "main" and self.e_answered():
            rows.extend(self._e_rows())
        if branch == "main" and self.u_checked_before_reader:
            rows.append(_shape(
                ClaimDeltaView, fqn=f"{PID}::claim-delta/old-base-u", op="change", entry_fqn=self.fqn("U"),
                line_fqn=MAIN, repo_id=REPO_ID, branch="main", request_fqn=f"{PID}::claim-review/old-base-u",
                # Checked on main as it stood before this leg moved it under U.
                after=_shape(ClaimStateView, verified_commit="c0ffee0"), applied_at="2026-10-24T20:46:10+00:00",
                applied_by=None, tier=self.code_tier, verdict=CODE_ANSWER,
            ))
        if branch == "main" and self.carried_at() is not None:
            at = datetime.fromtimestamp(self.carried_at() or 0, UTC).isoformat()
            rows.append(_shape(
                ClaimDeltaView, fqn=f"{PID}::claim-delta/carried", op="change", entry_fqn=self.fqn("U"),
                line_fqn=MAIN, repo_id=REPO_ID, branch="main", request_fqn=f"{PID}::claim-review/carry-u",
                after=_shape(ClaimStateView,
                             verified_commit="c0ffee1" if self.carry == "wrong-commit" else self.carry_sha),
                applied_at=at, applied_by=None, tier="carry",
            ))
        asked = self._after(self.swept_at, self.moved_at(MOVE_AWAY)[0]) if self.moved_at(MOVE_AWAY) else None
        if branch == "main" and self.carry == "model-asked" and asked is not None:
            rows.append(_shape(
                ClaimDeltaView, fqn=f"{PID}::claim-delta/asked", op="change", entry_fqn=self.fqn("U"),
                line_fqn=MAIN, repo_id=REPO_ID, branch="main", request_fqn=f"{PID}::claim-review/code-u-away",
                after=_shape(ClaimStateView, verified_commit="c0ffee9"),
                applied_at=datetime.fromtimestamp(asked, UTC).isoformat(), applied_by=None, tier=self.code_tier,
                verdict=CODE_ANSWER,
            ))
        rows.extend(self.h_rows(branch))
        if entry_fqn:
            rows = [r for r in rows if r["entry_fqn"] == entry_fqn]
        # In the route's own order (`claim_journal.DELTA_PAGE_CYPHER`): newest first, then by fqn.
        rows.sort(key=lambda r: r["fqn"])
        rows.sort(key=lambda r: r["applied_at"], reverse=True)
        return _shape(ClaimDeltaPage, deltas=rows, total=len(rows), has_more=False, offset=0)

    def _e_rows(self) -> list[dict[str, Any]]:
        """E's first answer, applied on its own, and the rows `e_journal` names after it — after the
        pair task `e_pair` names, when it marked E."""
        rows = []
        if self.e_pair:
            rows.append(_shape(
                ClaimDeltaView, fqn=f"{PID}::claim-delta/e-pair", op="change", entry_fqn=self.fqn("E"),
                line_fqn=MAIN, repo_id=REPO_ID, branch="main", request_fqn=self.e_pair_request(),
                after=_shape(ClaimStateView, text=""), applied_at=self._answered_at(self.e_pair_request()),
                applied_by=None, tier="short", verdict={**PAIR_ANSWER, "relation": self.e_pair},
            ))
        for n, tier in enumerate((self.e_tier, *self.e_journal)):
            measured = tier == "measured"
            # A completion carries the request of the answer it completes; a later task is its own.
            request = self.e_request() if n == 0 or measured else f"{PID}::claim-review/code-e-{n}"
            rows.append(_shape(
                ClaimDeltaView, fqn=f"{PID}::claim-delta/e-{n}", op="change", entry_fqn=self.fqn("E"),
                line_fqn=MAIN, repo_id=REPO_ID, branch="main", request_fqn=request,
                after=_shape(ClaimStateView, text=""), applied_at=f"2026-10-24T18:{3 + 2 * n:02d}:45+00:00",
                applied_by=None, tier=tier, verdict=_measured_verdict() if measured else CODE_ANSWER,
            ))
        return rows

    def context(self, path: str, branch: str, session: str = "") -> dict[str, Any] | None:
        """What the hook's road answers — ``None`` for a read it refuses (`refuse_first_read_on`)."""
        first = not any(name == branch for _, name in self.line_reads)
        self.line_reads.append((time.time(), branch))
        if first and branch == self.refuse_first_read_on:
            return None
        answer = self._context(path, branch)
        answer["knowledge"].extend(self.h_delivered(path, branch))
        # The body a reader is handed, as graph-service sends it: `content` on every entry.
        for entry in answer["knowledge"]:
            entry.setdefault("content", f"the body of {entry['fqn']}")
        if session:
            # The gateway records a delivery only for a reader that names its session, and says so.
            self.delivery_ids.append(f"delivery-{len(self.delivery_ids) + 1}")
            answer["delivery_id"] = self.delivery_ids[-1]
        return answer

    def _context(self, path: str, branch: str) -> dict[str, Any]:
        a, b, u = self.fqn("A"), self.fqn("B"), self.fqn("U")
        titles = {e: {"title": t, "type": "note"} for e, t in self.entries.items()}
        claims: dict[str, dict[str, Any]] = {}
        unchecked = ClaimLabel("not_checked_on_code")
        if path == "reporting/service.py" and branch == OTHER_LINE:
            if self.other_built_at() is not None:
                self.other_read_at.append(time.time())
            if u not in self.readings:
                # BR-3.1: a write nobody reported a tree for has no point until `NO_READING_GRACE`
                # (10 minutes) passes, and an anchor with no point is given to its own line only —
                # the live red of 2026-12-09 (`knowledge/note/aa982beb75524daaa5e3f9b77bac6cd6`).
                return {"knowledge": [], "withheld_knowledge": 0}
            if self.u_other == "verified-here":
                label = ClaimLabel("verified_on_code", commit="c0ffee1", comparable=True)
                claims[u] = claim_payload(ReaderClaim(u, "current", _stored(u, MAIN)), label, titles)
            elif self.u_other == "verified" or self.u_checked_before_reader:
                label = ClaimLabel("verified_on_other_code", commit="c0ffee1", differs=(U_SYMBOL,))
                claims[u] = claim_payload(ReaderClaim(u, "current", _stored(u, MAIN)), label, titles)
            else:  # U's position on main, borrowed: the code it was written on, no verdict
                claims[u] = claim_payload(ReaderClaim(u, "current", _baseline(u)), unchecked, titles)
            entries = [{"fqn": u, "title": titles[u]["title"]}]
        elif path == "reporting/service.py" and branch == CHECKED_LINE:
            reviewed = (CHECKED_LINE, self.u_line_request()) in self.applied
            if reviewed and self.u_checked == "reviewed":
                diverges = ClaimLabel("code_diverges", commit="c0ffee3", divergence="skips items with none on hand")
                claims[u] = claim_payload(ReaderClaim(u, "current", _stored(u, CHECKED)), diverges, titles)
            elif reviewed and self.u_checked == "main-verified":
                verified = ClaimLabel("verified_on_code", commit="c0ffee1", comparable=True)
                claims[u] = claim_payload(ReaderClaim(u, "current", _stored(u, MAIN)), verified, titles)
            elif reviewed and self.u_checked == "line-unchecked":
                claims[u] = claim_payload(ReaderClaim(u, "current", _stored(u, CHECKED)), unchecked, titles)
            else:  # main's verification, carried over to a line whose code moved past it
                label = ClaimLabel("verified_on_other_code", commit="c0ffee1", differs=(U_SYMBOL,))
                claims[u] = claim_payload(ReaderClaim(u, "current", _stored(u, MAIN)), label, titles)
            entries = [{"fqn": u, "title": titles[u]["title"]}]
        elif path == "reporting/service.py" and branch == "main":
            # R-KR-58: U's position on main is a decision now, and its code has moved. The reader is
            # told it is a decision nothing will re-check — unless the renderer forgot the kind.
            kind = "code_description" if self.decision == "reader-told-holding" else "decision"
            label = ClaimLabel("verified_on_other_code", commit="c0ffee1", differs=(U_SYMBOL,))
            claims[u] = claim_payload(ReaderClaim(u, "current", _stored(u, MAIN, kind=kind)), label, titles)
            # E is bound to the same file (restock_report), with no position of its own yet.
            entries = [{"fqn": e, "title": titles[e]["title"]} for e in (u, self.fqn("E")) if e]
        elif path == "inventory/models.py" and branch == "main":
            applied = ("main", self.pair_request()) in self.applied
            claim_a, claim_b = (_stored(a, MAIN), _stored(b, MAIN)) if applied else (_baseline(a), _baseline(b))
            verified = ClaimLabel("verified_on_code", commit="c0ffee1", comparable=False)
            if applied and self.ab_main in ("replaced", "unworded"):
                # The product writes the verdict's `what` on the edge both sides read (KR-41).
                words = "" if self.ab_main == "unworded" else AB_WORDS
                claims[a] = claim_payload(
                    ReaderClaim(a, "superseded", claim_a, superseded_by=(Relation(claim_b, "c0ffee1", words),)),
                    ClaimLabel("superseded"), titles)
                claims[b] = claim_payload(
                    ReaderClaim(b, "current", claim_b, replaces=(Relation(claim_a, "c0ffee1", words),)),
                    verified, titles)
            elif applied and self.ab_main == "b-not-naming-a":  # A dropped from the answer, B alone
                claims[b] = claim_payload(ReaderClaim(b, "current", claim_b), verified, titles)
            else:  # both stand: nothing applied, or the verdict did not read B as replacing A
                label = verified if applied else unchecked
                claims[a] = claim_payload(ReaderClaim(a, "current", claim_a), label, titles)
                claims[b] = claim_payload(ReaderClaim(b, "current", claim_b), label, titles)
            entries = [{"fqn": e, "title": titles[e]["title"]} for e in (a, b) if e in claims]
        else:
            entries = []
        # The producer's own step: an entry carries its position under `claim`.
        return {"knowledge": attach_claims(entries, claims, keep_archived=False), "replaced_approach": []}

    def request_reviews(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.ask == "missing":
            return 404, {"detail": "Not Found"}
        named = [str(f) for f in body.get("entry_fqns") or []]
        self.named_for_review.extend(named)
        marked = [f for f in named if f == self.fqn("U") and self.ask == "marked"]
        self.asked.extend(marked)
        return 200, _shape(RequestedReviewsResult, requested=marked, not_waiting=[f for f in named if f not in marked])

    def request_calibration(self) -> tuple[int, dict[str, Any]]:
        if self.measure == "missing":
            return 404, {"detail": "Not Found"}
        claimed = "someone-else::knowledge-review-calibration/1" if self.measure == "claims-a-set" else ""
        named = self.running_set or claimed
        if self.running_set:
            self.measurement_asked_at = "2026-10-14T10:37:04+00:00"
        return 200, _shape(
            RequestedCalibrationResult, calibration_fqn=named, probes=282 if named else 0,
            requested_by="smoke" if named else "", requested_at=self.measurement_asked_at,
        )

    def knowledge_review_settings(self) -> dict[str, Any]:
        read = sum(1 for entry in self.entries if self.weight(entry) > 0)
        queue = _shape(AgentWorkQueueSchema, resets_at="00:00 UTC", spent_today=0,
                       requested=len(self.asked) if self.settings_count_asked else None,
                       read_waiting=0 if self.read_defect == "page-silent" else read,
                       read_window_days=Settings.model_fields["claim_review_delivery_window_days"].default,
                       **self.kinds_on_the_page())
        return _shape(KnowledgeReviewSettingsSchema, model="claude-sonnet-5", enabled=True, queue=queue)

    def kinds_on_the_page(self) -> dict[str, int]:
        """What the settings page says waits, in all and by kind (KR-27). The product: two code tasks
        and the pairs the store holds waiting at this moment, adding up."""
        pairs = len(self.pairs_waiting())
        return {
            "kinds-not-said": {"waiting": 3},
            "all-code": {"waiting": 3, "waiting_code": 3, "waiting_pairs": 0},
            "all-pairs": {"waiting": 3, "waiting_code": 0, "waiting_pairs": 3},
            "kinds-off": {"waiting": 3, "waiting_code": 2, "waiting_pairs": 2},
            "pairs-short": {"waiting": 2 + pairs, "waiting_code": 2 + min(pairs, 1),
                            "waiting_pairs": max(pairs - 1, 0)},
        }.get(self.read_defect, {"waiting": 2 + pairs, "waiting_code": 2, "waiting_pairs": pairs})

    def branches(self) -> dict[str, Any]:
        rows = [{"name": "main", "repo_id": REPO_ID, "is_base": True, "overlay": {}}]
        if len(self.passed_at) >= self.other_recorded_by_pass:
            rows.append({"name": OTHER_LINE, "repo_id": REPO_ID, "is_base": False, "status": "active",
                         "overlay": {"computed_from": "c0ffee2"} if self.other_built_at() is not None else {}})
        if self.checked_pass_at() is not None:
            rows.append({"name": CHECKED_LINE, "repo_id": REPO_ID, "is_base": False, "status": "active",
                         "overlay": {"computed_from": "c0ffee3"} if self.checked_built_at() is not None else {}})
        return {"branches": rows}

    def code_window(self) -> dict[str, int | str]:
        """What the store would answer the leg's two reads (KR-6): seconds from the commit to the
        deadline, and seconds from the deadline to now — negative while it still waits."""
        return {
            "from_event": self.code_window_seconds,
            "from_now": 0 if self.asking_lifts_the_wait else -self.code_window_seconds,
            "asked_task": self.asked_task,
        }

    # -- KR-9: what the hook showed, folded, weighed --

    def standing(self, entry: str) -> int:
        """Requests standing for ``entry`` as the KR-9 step reads them. By the step every request the
        leg's sweeps raised has been answered (live 2026-10-21) — the old base's too, which carries no
        code window — so the only one standing is U's code task from the step's OWN move of main: the
        leg's second analysis, and a sweep after it, held by the code window until the decision step
        plants a decision."""
        if entry != self.fqn("U") or not self.raise_on_main_move or self.decision_planted:
            return 0
        moves = self.moved_at(MOVE_UNDER_U)
        if len(moves) < 2:  # noqa: PLR2004 — the step's move is the second of total_on_hand
            return 0
        return 1 if self._after(self.swept_at, moves[1]) is not None else 0

    def shown(self, entry: str, tier: str) -> int:
        """How often the aggregate, as last rolled up, holds ``entry`` reported in ``tier``."""
        if self.read_defect == "lost" or not self.rolled_up_at:
            return 0
        last = self.rolled_up_at[-1]
        return sum(1 for at, report in self.rendered
                   if at <= last and entry in str(report.get(tier) or "").split(","))

    def weight(self, entry: str) -> int:
        """The weight a sweep after the rollup wrote on ``entry``'s standing request; -1 for none."""
        if not self.standing(entry):
            return -1
        if self.read_defect == "unweighed" or self._after(self.swept_at, (self.rolled_up_at or [None])[-1]) is None:
            return 0
        return self.shown(entry, "whole") + (self.shown(entry, "named") if self.read_defect == "named-weighs" else 0)

    def knowledge_access(self) -> dict[str, Any]:
        """The access report as the gateway answers it: an item per entry the aggregate holds, every
        delivery count by the name `delivery_counts` copies it under."""
        items = []
        for entry, title in self.entries.items():
            counts = dict.fromkeys(DELIVERY_COUNT_FIELDS, 0)
            counts.update(shown_whole=self.shown(entry, "whole"), shown_named=self.shown(entry, "named"))
            if any(counts.values()):
                items.append({"fqn": entry, "title": title, "type": "note", "access_count": 1, **counts})
        return {"items": items}

    def decision_answer(self, ask: str) -> int:
        """What the store answers one read of the decision step (R-KR-58). The step makes its own
        subject — main moves again, the sweep raises U a code task, the code window keeps it
        standing — so "standing" answers 1 until the decision is planted and 0 after."""
        if ask == "plant":
            self.decision_planted = True
            return 1
        if ask == "standing":
            if not self.decision_planted:
                return 1
            return 1 if self.decision == "still-waiting" else 0
        return 0 if self.decision == "not-closed" else 1

    def read_the_checkout(self) -> None:
        """What a local project's analysis reads: the checkout's last commit, and its sha."""
        if self.lines_repo is None:
            return
        def git(*argv: str) -> str:
            return subprocess.run(  # noqa: S603
                ["git", "-C", str(self.lines_repo), *argv], check=True, capture_output=True, text=True,  # noqa: S607
            ).stdout.strip()
        subject = git("log", "-1", "--format=%s")
        self.moves.append((time.time(), subject))
        if subject == MOVE_AWAY:
            self.carry_sha = git("rev-parse", "HEAD")
        if subject == MOVE_UNDER_U and not self.under_u_sha:
            self.under_u_sha = git("rev-parse", "HEAD")

    def sweep_runs(self) -> list[dict[str, Any]]:
        if not self.swept_at:
            return []
        if len(self.swept_at) == 3:  # noqa: PLR2004 — the pair's sweep is the leg's third
            self.pair_sweep_seen_ended = True
        return [{"type": {"name": "ClaimReviewSweepWorkflow"},
                 "status": f"WORKFLOW_EXECUTION_STATUS_{self.sweep_status}"}]

    def branch_pass(self) -> dict[str, Any]:
        self.passed_at.append(time.time())
        if self.pass_failed:
            return {"run_id": "pass-1", "still_running": False, "failed": True,
                    "failure": "RefreshBranchRefs: the clone could not be fetched"}
        return {"run_id": "pass-1", "still_running": False, "failed": False, "failure": ""}


def _handler(product: Product) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base's name
            return

        def _answer(self, code: int, payload: object) -> None:
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            with product.lock:
                product.calls.append(f"GET {url.path}")
                if url.path == "/__fake/sweep-runs":
                    return self._answer(200, product.sweep_runs())
                if url.path == "/__fake/code-window":
                    return self._answer(200, product.code_window())

                if url.path == "/api/v1/admin/knowledge-review":
                    return self._answer(200, product.health())
                if url.path.endswith("/knowledge-review/journal"):
                    return self._answer(
                        200, product.journal(query.get("branch", ""), query.get("entry_fqn", "")),
                    )
                if url.path.endswith("/context-for-path"):
                    answer = product.context(
                        query.get("path", ""), query.get("branch", ""), query.get("session_id", ""),
                    )
                    if answer is None:
                        return self._answer(503, {"detail": "graph-service is unavailable"})
                    return self._answer(200, answer)
                if url.path == "/api/v1/telemetry/knowledge-access":
                    return self._answer(200, product.knowledge_access())
                if url.path.endswith("/branches"):
                    return self._answer(200, product.branches())
                if url.path.endswith("/knowledge-review-settings"):
                    return self._answer(200, product.knowledge_review_settings())
                if url.path.endswith(f"/knowledge/{product.fqn('H') or '-'}"):
                    return self._answer(200, product.h_entry())
                if url.path.startswith("/api/v1/analysis/"):
                    if product.analysis_status == "COMPLETED" and not product.analysed_at:
                        product.analysed_at.append(time.time())
                    failed = product.analysis_status == "FAILED"
                    return self._answer(200, {"status": product.analysis_status,
                                              "error_message": "clone failed" if failed else ""})
            return self._answer(404, {"detail": "not found"})

        def do_POST(self) -> None:
            url = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            with product.lock:
                product.calls.append(f"POST {url.path}")
                if url.path.endswith("/mcp/hooks/file-context"):
                    # mcp-server's render of the same read (HK-1.2): the hook's road to the reader.
                    query = {k: v[0] for k, v in parse_qs(url.query).items()}
                    ctx = product.context(query.get("path", ""), query.get("branch", ""), query.get("session_id", ""))
                    if ctx is None:
                        return self._answer(503, {"detail": "graph-service is unavailable"})
                    return self._answer(200, render_answer(ctx, body, url.query))
                if url.path == "/__fake/decision":
                    return self._answer(200, {"n": product.decision_answer(str(body.get("ask")))})
                if url.path == "/__fake/text":
                    return self._answer(200, {"rows": product.store_text(str(body.get("ask")), str(body.get("entry")))})
                if url.path == "/__fake/read":
                    entry, ask = str(body.get("entry")), body.get("ask")
                    if ask in ("read-count", "read-bait"):
                        read = product.stored_read() if entry == product.fqn("U") else None
                        if read is None:
                            return self._answer(200, {"n": -1})
                        bait = int(any(name.endswith("carry_bait") for name in read))
                        return self._answer(200, {"n": len(read) if ask == "read-count" else bait})
                    if ask in ("quoted", "placed", "unanchored"):
                        if entry != product.fqn("U"):
                            return self._answer(200, {"n": -1})
                        return self._answer(200, {"n": product.quotes_answer(str(ask))})
                    if ask == "held-out":
                        held = product.carry == "held-out" and bool(product.moved_at(MOVE_AWAY))
                        return self._answer(200, {"n": int(held and entry == product.fqn("U"))})
                    n = product.standing(entry) if ask == "standing" else product.weight(entry)
                    return self._answer(200, {"n": n})
                if url.path == "/api/v1/telemetry/hook-events":
                    payload = body.get("payload") or {}
                    if body.get("event_type") == "knowledge_rendered" and body.get("session_id") \
                            and payload.get("delivery_id") in product.delivery_ids:
                        product.rendered.append((time.time(), payload))
                    return self._answer(202, {})
                if url.path == "/__fake/trigger":
                    schedule = body.get("schedule")
                    if schedule == "claim-review-sweep":
                        product.swept_at.append(time.time())
                    elif schedule == "knowledge-review-dispatch":
                        product.dispatches += 1
                        product.dispatched_at.append(time.time())
                    elif schedule == ROLLUP_KNOWLEDGE_ACCESS_SCHEDULE_ID:
                        product.rolled_up_at.append(time.time())
                    return self._answer(200, {})
                if url.path.endswith("/knowledge"):
                    title = str(body.get("title") or "")
                    if product.refuse_write and title.startswith(f"Smoke knowledge review {product.refuse_write} "):
                        return self._answer(503, {"detail": "graph-service unavailable"})
                    entry = f"{PID}::knowledge/note/{len(product.entries)}"
                    product.entries[entry] = title
                    product.written_at.append(time.time())
                    answer: dict[str, object] = {"fqn": entry, "title": title}
                    if body.get("held_reason") and product.held_entry != "not-held":
                        # HK-D25's table: a held write binding code keeps its hold and the lines it was given.
                        answer.update(held_reason=body["held_reason"], held_author_lines=body.get("held_author_lines"))
                    return self._answer(201, answer)
                if url.path.endswith("/knowledge-tree"):
                    # The writer's own tree, as the `knowledge-tree` hook reports it (R-KR-55), names the
                    # entries it is the reading OF (`fqns`): those get their point on the next pass.
                    product.readings.extend(str(fqn) for fqn in body.get("fqns") or [])
                    return self._answer(200, {"readings": len(body.get("fqns") or [])})
                if url.path.endswith("/knowledge-review/calibration/requests"):
                    return self._answer(*product.request_calibration())
                if url.path.endswith("/knowledge-review/requests"):
                    return self._answer(*product.request_reviews(body))
                if url.path.endswith("/branches/sync"):
                    return self._answer(200, product.branch_pass())
                if url.path == "/api/v1/analysis":
                    # Counted where the leg ASKS, not where it polls: the status handler records
                    # the first COMPLETED only, so a second analysis was invisible to the gate.
                    product.analyses_asked.append(time.time())
                    product.read_the_checkout()
                    return self._answer(200, {"job_id": "job-1"})
            return self._answer(404, {"detail": "not found"})

    return Handler


_FAKE_DOCKER = """\
#!/usr/bin/env python3
import json, os, sys, urllib.request
args = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as out:
    out.write(" ".join(args) + "\\n")
api = os.environ["FAKE_API"]
if args[:1] == ["ps"]:
    print(os.environ.get("FAKE_TEMPORAL_CID", ""))
elif args[:1] == ["inspect"]:
    print("172.30.1.29 ")
elif args[:1] == ["exec"]:
    if "-i" in args:
        # The leg reads a request's deadline from the store (KR-6): no route carries it. The query
        # arrives on stdin and names itself, so the stand-in answers the shape cypher-shell prints.
        query = sys.stdin.read()
        window = json.loads(urllib.request.urlopen(api + "/__fake/code-window").read().decode())
        def decision(ask):
            request = urllib.request.Request(api + "/__fake/decision", method="POST",
                                             data=json.dumps({"ask": ask}).encode(),
                                             headers={"Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(request).read().decode())["n"]
        if "claim-reviews:wait-from-event" in query:
            print("n"); print(window["from_event"])
        elif "claim-reviews:wait-from-now" in query:
            # cypher-shell prints NOTHING for an empty result, not even the header (5.26, measured
            # 2026-10-27): a read of pending tasks finds no answered one, and no read finds a task
            # nobody asked for.
            asked = window["asked_task"]
            if asked == "pending" or (asked == "answered" and 'r.status = "pending"' not in query):
                print("n"); print(window["from_now"])
        elif ("claim-reviews:on-hand-fingerprint" in query or "claim-reviews:requests-of" in query
              or "claim-reviews:position-of" in query or "claim-reviews:code-tasks-of" in query
              or "claim-reviews:pairs-waiting" in query or "claim-reviews:pairs-of" in query
              or "claim-reviews:pair-tasks-of" in query):
            # What `main-moved-raises-a-code-task` reads and its red prints (KR-64, KR-66), and the
            # pairs the half «with a pair» holds the settings page to (KR-66): rows, not a number.
            ask = query.split("claim-reviews:", 1)[1].split()[0]
            request = urllib.request.Request(api + "/__fake/text", method="POST",
                                             data=json.dumps({"ask": ask, "entry": args[-1]}).encode(),
                                             headers={"Content-Type": "application/json"})
            rows = json.loads(urllib.request.urlopen(request).read().decode())["rows"]
            if rows:
                print("value")
                for row in rows:
                    print(row)
        elif "claim-reviews:plant-a-decision" in query:
            print("n"); print(decision("plant"))
        elif "claim-reviews:standing-code-tasks" in query:
            print("n"); print(decision("standing"))
        elif "claim-reviews:closed-by-kind" in query:
            print("n"); print(decision("closed"))
        elif ("claim-reviews:standing-requests" in query or "claim-reviews:standing-weight" in query
              or "claim-reviews:held-out" in query
              or "claim-reviews:read-count" in query or "claim-reviews:read-bait" in query
              or "claim-reviews:quoted" in query or "claim-reviews:placed" in query
              or "claim-reviews:unanchored" in query):
            # The entry is the last argument `sh -c` is handed, as the leg passes it.
            ask = ("standing" if "standing-requests" in query else
                   "held-out" if "held-out" in query else
                   "read-count" if "read-count" in query else
                   "read-bait" if "read-bait" in query else
                   "quoted" if "claim-reviews:quoted" in query else
                   "placed" if "claim-reviews:placed" in query else
                   "unanchored" if "claim-reviews:unanchored" in query else "weight")
            request = urllib.request.Request(api + "/__fake/read", method="POST",
                                             data=json.dumps({"ask": ask, "entry": args[-1]}).encode(),
                                             headers={"Content-Type": "application/json"})
            print("n"); print(json.loads(urllib.request.urlopen(request).read().decode())["n"])
        else:
            sys.exit(2)
    elif "schedule" in args and "list" in args:
        print(json.dumps([{"scheduleId": s} for s in os.environ["FAKE_SCHEDULES"].split(",") if s]))
    elif "schedule" in args and "trigger" in args:
        schedule = args[args.index("--schedule-id") + 1]
        assert args[args.index("--overlap-policy") + 1] == "BufferOne", args
        request = urllib.request.Request(api + "/__fake/trigger", data=json.dumps({"schedule": schedule}).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(request).read()
    elif "workflow" in args and "list" in args:
        print(urllib.request.urlopen(api + "/__fake/sweep-runs").read().decode())
    else:
        sys.exit(2)
else:
    sys.exit(2)
"""


@pytest.fixture
def lines_repo(tmp_path: Path) -> Path:
    """The fixture's main as a git repository — the tree the leg cuts its line from."""
    repo = tmp_path / "lines"
    shutil.copytree(FIXTURE, repo)
    ident = ["-c", "user.email=t@example.com", "-c", "user.name=t"]
    for argv in (["init", "-q", "-b", "main"], ["add", "-A"], [*ident, "commit", "-q", "-m", "fixture"]):
        subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True)  # noqa: S603, S607
    return repo


@pytest.fixture
def serve() -> Iterator[Any]:
    servers: list[ThreadingHTTPServer] = []

    def start(product: Product) -> str:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(product))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in servers:
        server.shutdown()


def _run(
    tmp_path: Path, base: str, product: Product, lines_repo: Path, *, docker: bool = True,
    host_job: str = "200", switch: str | None = None, quiet: str = "0", host_side: bool = True,
) -> str:
    """Source the real leg against the stand-ins; return what it printed."""
    product.lines_repo = lines_repo
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # The interpreter running this test, not whatever `python3` resolves to: a pyenv shim needs a
    # PATH this directory deliberately does not give it, and then every helper of the leg is silent.
    (bin_dir / "python3").symlink_to(sys.executable)
    for tool in ("curl", "git", "mktemp", "rm", "date", "sleep", "cat", "wc"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    if docker:
        fake = bin_dir / "docker"
        fake.write_text(_FAKE_DOCKER)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "SMOKE_"))}
    # The stand-in directory ALONE: this host has a real docker, and it must not answer.
    env.update({
        "PATH": str(bin_dir), "FAKE_API": base, "FAKE_TEMPORAL_CID": "abc123",
        "FAKE_DOCKER_LOG": str(tmp_path / "docker.log"), "FAKE_SCHEDULES": ",".join(product.schedules),
        "SMOKE_REVIEW_LINES_HOST_PATH": str(lines_repo), "SMOKE_KNOWLEDGE_REVIEW_QUIET": quiet,
        "SMOKE_KNOWLEDGE_REVIEW_BUDGET": "2", "SMOKE_KNOWLEDGE_REVIEW_SWEEP_BUDGET": "2",
        "SMOKE_KNOWLEDGE_REVIEW_POLL": "0.05", "SMOKE_BRANCH_PASS_BUDGET": "2", "SMOKE_BRANCH_PASS_POLL": "0.05",
        "SMOKE_KNOWLEDGE_REVIEW_ANALYSIS_BUDGET": "2", "SMOKE_KNOWLEDGE_REVIEW_ROLLUP_BUDGET": "2",
        # The stand's mcp-server is this fake too: left unset, a gate on 127.0.0.1 would name the
        # mcp-server of this machine (`smoke_mcp_url`) — another stand.
        "SMOKE_MCP_URL": f"{base}/mcp",
    })
    if not host_side:
        env.pop("SMOKE_REVIEW_LINES_HOST_PATH")
    if switch is not None:
        env["SMOKE_KNOWLEDGE_REVIEW_LEG"] = switch
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
        BASE="{base}"
        HOST_JOB_STATUS="{host_job}"
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        smoke_curl() {{ curl "$@"; }}
        source {LINES_LEG}
        source {LEG}
        knowledge_review_plant {PID} {REPO_ID}
        knowledge_review_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["/bin/bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
        timeout=120, check=False, env=env,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def _leg_statement(name: str) -> str:
    """The Cypher the leg keeps under ``name`` — a single-quoted shell string."""
    return LEG.read_text(encoding="utf-8").split(f"\n{name}='", 1)[1].split("'", 1)[0]


def _totals(out: str) -> tuple[int, int, int]:
    found = re.search(r"TOTALS pass=(\d+) fail=(\d+) warn=(\d+)", out)
    assert found, out
    return int(found[1]), int(found[2]), int(found[3])


class TestTheRoadIsJudged:
    def test_a_healthy_product_passes_every_marker(self, tmp_path: Path, serve: Any, lines_repo: Path) -> None:  # noqa: ANN401
        """The control. Every marker PASS, and the product was asked along the road it runs."""
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo)
        for marker in MARKERS:
            assert f"PASS  {marker}" in out, (marker, out)
        assert _totals(out) == (len(MARKERS), 0, 0) and "exit=0" in out, out
        log = (tmp_path / "docker.log").read_text()
        trigger = "schedule trigger --schedule-id {} --overlap-policy BufferOne"
        # Three for the pair half; one after main moved, one after the checked line was built; one
        # after the carry step moved carry_bait (KR-12); three for the KR-9 step — one that raises U a
        # task by moving main again, one after each of its two
        # readings is rolled up; one for the escalation step (E's code task is the old base's, raised
        # once main moved), and two for the decision step — one that raises U a task by moving main
        # again, one after its position is made a decision (R-KR-58); one for the held entry H, after main
        # said it does not hold, that asks the line its author's checkouts reported on (HK-D25).
        assert log.count(trigger.format("claim-review-sweep")) == 13, log
        assert log.count(trigger.format(ROLLUP_KNOWLEDGE_ACCESS_SCHEDULE_ID)) == 2, log
        # None for the escalation step: E's code task was taken by the dispatch after main moved, and
        # its answer is judged as it stands (2026-10-24) — no review of E is asked for again. One for H on
        # its author's line: main's answer about it came with U's, and that line is asked only after it.
        assert log.count(trigger.format("knowledge-review-dispatch")) == 4, log
        assert product.fqn("E") not in product.named_for_review, product.named_for_review
        # The pair's verdict and both of U's applied themselves, each on its own line; the leg asked
        # nothing of a proposals page or a Marks catalogue (KR-32).
        assert not [call for call in product.calls if "/proposals" in call or "/claims" in call], product.calls
        assert product.applied_on_its_own == product.applied, product.applied
        assert product.applied == [
            ("main", product.pair_request()), ("main", product.u_main_request()),
            (CHECKED_LINE, product.u_line_request()),
        ], product.applied
        assert len(product.analysed_at) == 1 and product.analysed_at[0] < product.swept_at[3], (
            "main was analysed again before the sweep that was to see it moved"
        )
        # Asked four times: once for the code task U's own line must raise, once for the carry step's
        # move of carry_bait, once each for the KR-9 and the decision steps, which make their own
        # standing task the same way rather than hoping one is left over.
        assert len(product.analyses_asked) == 4, product.analyses_asked  # noqa: PLR2004
        assert [subject for _, subject in product.moves] == [MOVE_UNDER_U, MOVE_AWAY, MOVE_UNDER_U, MOVE_UNDER_U]
        # The other line was cut from the main U was written on, the checked line from main moved.
        git = ["git", "-C", str(lines_repo)]
        diff = subprocess.run(  # noqa: S603
            [*git, "diff", f"{OTHER_LINE}~1", OTHER_LINE, "--", "reporting/service.py"],
            check=True, capture_output=True, text=True,
        ).stdout
        assert "if item.on_hand > 0" in diff, diff
        moved = subprocess.run(  # noqa: S603
            [*git, "log", "-1", "--format=%s", "main"], check=True, capture_output=True, text=True,
        ).stdout.strip()
        assert moved == "total_on_hand says what it counts", moved
        assert "    # Every item counts" in (lines_repo / "reporting" / "service.py").read_text(), (
            "the move was committed in the checkout, which a local project's analysis reads"
        )
        # `main~3`, not `main`: the carry, the KR-9 and the decision steps each move main once more
        # AFTER this line was cut — those moves are what raise the tasks they then read.
        cut = subprocess.run([*git, "merge-base", "--is-ancestor", "main~3", CHECKED_LINE], check=False)  # noqa: S603
        assert cut.returncode == 0, "the checked line is cut from the main this leg moved under U"
        on_line = subprocess.run(  # noqa: S603
            [*git, "show", f"{CHECKED_LINE}:reporting/service.py"], check=True, capture_output=True, text=True,
        ).stdout
        assert "# Every item counts" in on_line and "if item.on_hand > 0" in on_line, (
            "the checked line holds main's move and rewrites total_on_hand past it"
        )

    @pytest.mark.parametrize(("product", "says"), [
        (Product(carry="not-carried"), "no row of tier carry in the journal of main since the move"),
        (Product(carry="wrong-commit"), "the carry left U on main verified on ['c0ffee1'], not on"),
        (Product(carry="model-asked"), "the model answered about the code of U since the move (agent change)"),
    ], ids=["raised-and-never-carried", "carried-to-the-old-commit", "the-model-was-asked"])
    def test_a_shift_the_sweep_did_not_carry_is_one_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, says: str,  # noqa: ANN401
    ) -> None:
        """KR-12: main moved under U only in code its verdict did not read, and the product asked the
        model again — exactly this step is red, every other marker as in the control."""
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert _RED["a-verdict-is-carried"] in out and says in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    def test_a_verdict_not_judged_yet_is_waited_for_in_the_journal(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """Seen live 2026-10-22: an answered verdict stands for a moment before the run's own applier
        judges it. The journal lists it only once judged, so the leg waits for it there — it never
        takes a verdict not judged yet for one, and nobody applies anything (KR-32)."""
        product = Product(judged_late=True)
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert product.listed_unjudged, "the first read found the pair's verdict not judged yet"
        assert "PASS  knowledge-review[applied-on-its-own]" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out

    @pytest.mark.parametrize(("product", "says"), [
        (Product(carry="held-out"), "held out for the model"),
        (Product(carry="bait-read"), "named carry_bait as code it read"),
        (Product(carry="nothing-read"), "names no code it read"),
    ], ids=["held-out", "the-reviewer-read-the-bait", "nothing-read"])
    def test_a_carry_the_product_rightly_did_not_make_is_a_declared_skip(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, says: str,  # noqa: ANN401
    ) -> None:
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert "SKIP  knowledge-review[a-verdict-is-carried] — " in out and says in out, out
        assert "carry is NOT verified on this run" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 0, 0), out

    @pytest.mark.parametrize(("product", "says"), [
        (Product(quotes="unplaced"), "the host worker places none (is it older than KR-13?)"),
        (Product(quotes="uncounted"), "counted -1 of its 2 placed quote(s) as not held"),
    ], ids=["the-worker-places-no-quote", "graph-service-counts-nothing"])
    def test_a_verdict_whose_quotes_the_check_cannot_hold_is_one_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, says: str,  # noqa: ANN401
    ) -> None:
        """KR-13: U's verdict on main quoted code, and either no quote says where it lies — a host
        worker older than the tree — or the capture never counted what its check holds of them: the
        sweep then cannot see the code the verdict stands on move. Exactly this step is red."""
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert _RED["a-quote-is-placed"] in out and says in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    def test_a_verdict_that_quoted_no_code_is_a_declared_skip(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(quotes="none-quoted")
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert "SKIP  knowledge-review[a-quote-is-placed] — U's verdict on main quoted no code" in out, out
        assert "KR-13 is NOT verified on this run" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 0, 0), out

    def test_review_switched_off_is_red_and_nothing_is_written(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(schedules=("knowledge-review-dispatch", "mr-review-sweep"))
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["switched-on"] in out and "claim-review-sweep" in out, out
        assert _totals(out) == (0, 1, 0) and not product.entries, out

    def test_a_refused_write_is_red(self, tmp_path: Path, serve: Any, lines_repo: Path) -> None:  # noqa: ANN401
        product = Product(refuse_write="U")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["entries-taken"] in out and "U: HTTP 503" in out, out
        assert "verdict-reached" not in out.replace("knowledge-review verdicts", ""), out

    def test_a_failed_branch_pass_is_red_and_nothing_after_it_is_judged(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(pass_failed=True)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["a-save-raises-no-code-check"] in out and "did not end well" in out, out
        assert "SKIP  knowledge-review verdicts — the entries were never anchored" in out, out
        assert _totals(out)[1] == 1, out

    @pytest.mark.parametrize(("product", "says"), [
        (Product(sweep_status="FAILED"), "failed"),
        (Product(sweep_status="RUNNING"), "running after"),
        (Product(code_raised_on_save=3), "raised a code task for entries that were only saved"),
    ], ids=["sweep-failed", "sweep-never-ends", "a-save-raised-a-code-check"])
    def test_a_save_that_is_not_shown_to_raise_nothing_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, says: str,  # noqa: ANN401
    ) -> None:
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["a-save-raises-no-code-check"] in out and says in out, out

    @pytest.mark.requirement("R-KR-07", "R-KR-01")
    def test_a_save_that_queues_the_old_base_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """KC-3.1: entries written after main's commit wait for newer code — a save is no reason."""
        product = Product(old_base_on_save=2)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["a-save-queues-no-old-base"] in out and "queued 2 entries as the old base" in out, out
        assert _totals(out)[1] == 1, out

    @pytest.mark.requirement("R-KR-07")
    def test_main_moving_past_entries_nobody_checked_without_queueing_them_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The old base is judged without a worker, and its red stops nothing after it."""
        product = Product(queue_old_base_on_main_move=False)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["old-base-queued"] in out and "none without a verdict was queued" in out, out
        assert "PASS  knowledge-review[main-moved-raises-a-code-task]" in out, out
        assert "PASS  knowledge-review[other-code-is-reviewed]" in out, out
        # With nothing queued as the old base, E has no code task either: the escalation step says
        # so plainly instead of adding a second red for the one violation (KR-8).
        assert "nothing was queued as the old base, so E has no code task" in out, out
        # Nor was main asked about H, and the held entry's step says so the same way (HK-D25).
        assert "nothing was queued as the old base, so the default line was never asked about H" in out, out
        # The KR-9 step makes its own standing request and is judged as usual.
        assert f"PASS  {READ_MARKER}" in out, out
        assert _totals(out) == (len(MARKERS) - 3, 1, 0), out

    @pytest.mark.requirement("R-KR-07")
    def test_an_old_base_queued_before_this_leg_moved_main_is_green(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The gate of 2026-10-14: section 16zd commits on the fixture's main before this leg runs, so
        main's tip is newer than the entries by the time the pair's sweep runs, and that sweep queues
        them. `OLD_BASE_SCOPE_CYPHER` raises each text once, so the leg's own sweep after its own move
        has nothing left to queue — and a leg reading the growth across that sweep alone read the
        product's right answer as a failure. The growth is measured from the writes, where 16zf
        measured none."""
        product = Product(queue_old_base_on_main_move=False, old_base_before_the_move=3)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[old-base-queued]" in out, out
        assert "an earlier sweep of this run queued 3 entries no review checked" in out, out
        assert "PASS  knowledge-review[a-save-queues-no-old-base]" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out

    @pytest.mark.requirement("R-KR-07", "R-KR-01")
    def test_an_old_base_queued_only_while_the_code_was_older_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The growth is measured FROM THE WRITES, so entries queued only back when main's code was
        still older than them do not answer for a sweep that queued nothing afterwards. A leg asking
        merely whether any old base stands at the end would call this product's two defects one."""
        product = Product(old_base_on_save=2, queue_old_base_on_main_move=False)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["a-save-queues-no-old-base"] in out, out
        assert _RED["old-base-queued"] in out and "(2 at the writes)" in out, out
        assert _totals(out)[1] == 2, out

    def test_a_line_never_built_is_red_and_its_question_is_declared_unasked(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(overlay_built=False)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["other-line-built"] in out, out
        assert "PASS  knowledge-review[superseded-carries-the-reviewer-s-words]" in out, out
        for marker in ("unchecked-is-not-reviewed-on-other-code", "other-code-reader-is-not-told-verified"):
            assert f"WARN  knowledge-review[{marker}] NOT checked: its overlay was not built" in out, out
        # The held entry's author's line is that line: its step says so plainly, which costs a PASS (HK-D25).
        held = "SKIP  knowledge-review[a-held-entry-goes-to-its-author-s-line] — the author's line was not built"
        assert held in out, out
        assert _totals(out) == (len(MARKERS) - 4, 1, 2), out

    def test_the_leg_reads_on_each_line_it_cuts_before_the_pass_that_builds_it(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """KR-20: a line pushed with its work on it is still at the tip it was first recorded at, and the
        product builds no overlay nobody asked for. The leg acts as the line's developer, for both lines it
        cuts: the pass that records the line, a read on it through the hook's road, then the pass that builds
        it. Its stand-in builds a line only after such a read, so a leg that stopped reading is red here."""
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[other-line-built]" in out, out
        assert "PASS  knowledge-review[other-code-is-raised]" in out, out
        other_read = product.read_after(OTHER_LINE, product.passed_at[0])
        assert other_read is not None and other_read < product.passed_at[1], (product.line_reads, product.passed_at)
        assert product.read_after(CHECKED_LINE, product.checked_pass_at()) is not None, product.line_reads

    def test_a_line_the_first_pass_did_not_record_is_brought_in_before_it_is_read(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The pass pressed after the push may join one that listed the refs before it: the line is not in
        the graph yet, a read on it would stamp nothing, so the leg presses once more and reads after that."""
        product = Product(other_recorded_by_pass=2)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[other-line-built]" in out, out
        assert product.read_after(OTHER_LINE, product.passed_at[1]) is not None, (product.line_reads, product.passed_at)

    def test_a_read_the_road_refuses_is_red_on_other_line_built_with_what_it_answered(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """A read that did not land stamps nobody: the leg says so rather than waiting out its budget for an
        overlay nobody asked for, and the steps that need the line are declared unasked."""
        product = Product(refuse_first_read_on=OTHER_LINE)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["other-line-built"] in out and "was not answered with a context" in out, out
        for marker in ("unchecked-is-not-reviewed-on-other-code", "other-code-reader-is-not-told-verified"):
            assert f"WARN  knowledge-review[{marker}] NOT checked: its overlay was not built" in out, out

    def test_a_review_raised_for_the_other_line_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The stand on 2026-10-07: a branch's differing code raised a review of every unchecked entry."""
        product = Product(raise_for_other_line=True)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["unchecked-is-not-reviewed-on-other-code"] in out and "raised 1 review(s)" in out, out
        assert _totals(out)[1] == 1, out

    def test_no_pair_raised_is_one_red_and_the_other_line_is_still_judged(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(pairs=0)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["pair-raised"] in out and "no pair task was raised" in out, out
        assert "PASS  knowledge-review[other-code-reader-is-not-told-verified]" in out, out
        assert "knowledge-review[verdict-reached]" not in out, out
        # U's two code tasks were dispatched, and E's with the first of them, then H's on its author's line:
        # S-4 with a checked entry, the escalation step and the held entry's do not wait on the pair.
        assert product.dispatches == 3 and "PASS  knowledge-review[other-code-is-reviewed]" in out, out
        assert f"PASS  {ROUTE_MARKER}" in out, out
        assert _totals(out) == (len(MARKERS) - 5, 1, 0), out

    def test_a_pair_never_answered_is_red(self, tmp_path: Path, serve: Any, lines_repo: Path) -> None:  # noqa: ANN401
        product = Product(answer_pair=False)
        out = _run(tmp_path, serve(product), product, lines_repo, host_job="200")
        assert _RED["verdict-reached"] in out and "the pair has no verdict on main" in out, out

    def test_no_verdict_is_red_with_the_page_s_words(self, tmp_path: Path, serve: Any, lines_repo: Path) -> None:  # noqa: ANN401
        product = Product(worker=False)
        out = _run(tmp_path, serve(product), product, lines_repo, host_job="200")
        assert _RED["verdict-reached"] in out and "waiting_for_worker" in out, out

    def test_without_a_worker_the_page_must_say_why(self, tmp_path: Path, serve: Any, lines_repo: Path) -> None:  # noqa: ANN401
        product = Product(worker=False)
        out = _run(tmp_path, serve(product), product, lines_repo, host_job="503")
        assert "PASS  knowledge-review[says-why-it-waits]" in out and "OutOfBandUnreached" in out, out
        assert "WARN  knowledge-review verdicts NOT checked" in out, out
        assert "knowledge-review[verdict-reached]" not in out, out

    def test_without_a_worker_a_silent_page_is_red(self, tmp_path: Path, serve: Any, lines_repo: Path) -> None:  # noqa: ANN401
        product = Product(worker=False, worker_page_says=False)
        out = _run(tmp_path, serve(product), product, lines_repo, host_job="503")
        assert _RED["says-why-it-waits"] in out, out

    def test_a_held_verdict_is_red_and_says_what_holds_it(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """KR-32: a verdict its second opinion did not confirm is held, and nothing applies it — not the
        applier, not a person. The leg's project names no second opinion, so a held verdict there is
        the product holding what nothing should, named with its cause."""
        product = Product(held=("pair",))
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["applied-on-its-own"] in out and "nothing applies a held verdict" in out, out
        assert "the second opinion disagreed — claude-opus-5-5: still_holds no" in out, out
        assert ("main", product.pair_request()) not in product.applied, "nothing applied the held verdict"

    @pytest.mark.parametrize(("product", "says"), [
        (Product(ab_main="both-current"), "A still arrives as a current position"),
        (Product(ab_main="b-not-naming-a"), "B does not name A"),
        (Product(ab_main="unworded"), "without the reviewer's words"),
    ], ids=["a-still-stands", "b-does-not-name-a", "superseded-without-words"])
    def test_a_replaced_entry_that_still_reads_as_itself_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, says: str,  # noqa: ANN401
    ) -> None:
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["superseded-carries-the-reviewer-s-words"] in out and says in out, out

    @pytest.mark.parametrize(("product", "says", "skipped", "escalates"), [
        # An analysis that cannot run also stops the KR-9 and the decision steps from making their
        # own subject, and the escalation step from having an old base to queue E's code task; each
        # declares its own skip rather than printing a second red for one violation.
        (Product(analysis_status="FAILED"), "the analysis ended FAILED: clone failed", 2, False),
        (Product(analysis_status="RUNNING"), "the analysis is RUNNING after 2 s", 2, False),
        # Here the analysis runs and only the raise is missing: the KR-9 step finds nothing standing
        # and says so; the escalation and the decision steps are judged as usual.
        (Product(raise_on_main_move=False), "no code task was raised", 1, True),
    ], ids=["analysis-failed", "analysis-never-ends", "no-code-task"])
    def test_main_moving_under_u_without_a_code_task_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, says: str,  # noqa: ANN401
        skipped: int, escalates: bool,
    ) -> None:
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["main-moved-raises-a-code-task"] in out and says in out, out
        for marker in ("a-code-task-waits-for-the-code-window", "old-base-queued", "a-person-asks-first",
                       "asking-lifts-the-code-wait", "a-measurement-is-asked-for", "checked-on-main",
                       "other-code-is-raised", "other-code-is-reviewed"):
            assert f"knowledge-review[{marker}]" not in out, (marker, out)
        # The carry step and the quote step need U checked on main, so they say nothing either (KR-12,
        # KR-13).
        assert CARRY_MARKER not in out and QUOTE_MARKER not in out, out
        # A declared skip is one fewer PASS as well as one more WARN; the escalation step's skip and the
        # held entry's (no old base, so main was never asked about H) are printed plainly rather than as a
        # WARN, so each only costs a PASS.
        assert _totals(out) == (len(MARKERS) - 11 - skipped - (0 if escalates else 2), 1, skipped), out

    @pytest.mark.parametrize(("product", "facts"), [
        # The analysis re-read the function and no task came: the cause is past the analysis.
        (Product(raise_on_main_move=False),
         ["total_on_hand's fingerprint on main: before the move \"fp-main\", after the analysis \"fp-moved\"",
          "U's requests: none",
          f'U\'s position on main: "code_description {{\\"{U_SYMBOL}\\": \\"fp-main\\"}} at c0ffee1"']),
        # The analysis did not re-read it: the two fingerprints are the same, and the red says so.
        (Product(raise_on_main_move=False, analysis_rereads=False),
         ["before the move \"fp-main\", after the analysis \"fp-main\""]),
        # The live red of 2026-11-23: U's position holds the moved code under the commit before the move.
        (Product(raise_on_main_move=False, u_position_took_moved_code=True, old_base_before_the_move=4),
         ["U's requests: \"code answered [old_base] raised 2026-11-23T06:14:21Z\"",
          f'\\"{U_SYMBOL}\\": \\"fp-moved\\"}} at c0ffee1'], ),
        # A failed analysis is red with the same facts: nothing moved in the store.
        (Product(analysis_status="FAILED"), ["after the analysis \"fp-main\"", "U's requests: none"]),
        # The handle the leg's header names for this red: an analysis budget shorter than the analysis.
        (Product(analysis_status="RUNNING"),
         ["the analysis is RUNNING after 2 s — total_on_hand's fingerprint on main: before the move \"fp-main\""]),
    ], ids=["raised-nothing", "analysis-kept-the-code", "position-took-the-moved-code", "analysis-failed",
            "analysis-never-ends"])
    def test_a_red_main_move_names_what_the_store_held_before_the_project_is_gone(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, facts: list[str],  # noqa: ANN401
    ) -> None:
        """KR-64: the gate deletes the project when it ends, so the red must carry what tells its causes
        apart — the fingerprint the move was meant to change, before and after the analysis, U's requests
        with their reasons and statuses, U's position on main and what the health row counted. On
        2026-11-23 none of it was printed, and the cause had to be found by another run."""
        out = _run(tmp_path, serve(product), product, lines_repo)
        red = next((line for line in out.splitlines() if _RED["main-moved-raises-a-code-task"] in line), "")
        assert red, out
        for fact in facts:
            assert fact in red, (fact, red)
        assert "raised_by_reason " in red, red

    @pytest.mark.requirement("R-KR-02")
    def test_a_code_task_raised_for_another_of_the_product_s_reasons_is_the_code_task(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """KR-66: a verdict recorded while the analysis after the move was rewriting the line stands
        uncompared, and the next sweep raises it for whichever of the product's reasons holds then.
        The step reads the task from the store; counted by the reason `code_changed` in the health
        row, this run read as «no code task was raised»."""
        product = Product(u_task_reason=REASON_CODE_CAUGHT_UP)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert REASON_CODE_CHANGED not in product.raised_by_reason(), "the control: nothing counts as code_changed"
        assert ("PASS  knowledge-review[main-moved-raises-a-code-task]: main's total_on_hand moved under U, and a "
                f'code task stands for U that did not before the move: "{product.u_main_request()} '
                f'[{REASON_CODE_CAUGHT_UP}]"') in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out

    def test_a_code_task_that_stood_before_the_move_is_not_one_the_move_raised(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """U's old-base task waits through the move and the sweep raises nothing for it: a code task
        of U's stands, and it is not the move's — the red names it as what stood before."""
        product = Product(old_base_before_the_move=4, u_old_base_still_waits=True, raise_on_main_move=False)
        # No host worker: nothing answers the standing task, so the leg moves main under it as it stands.
        out = _run(tmp_path, serve(product), product, lines_repo, host_job="404")
        red = next((line for line in out.splitlines() if _RED["main-moved-raises-a-code-task"] in line), "")
        assert "no code task was raised" in red, out
        assert (f'U\'s code tasks standing before the move: "{product.u_old_base_request()} [{REASON_OLD_BASE}]" — '
                "total_on_hand's fingerprint on main") in red, red

    def test_the_task_the_move_raised_is_named_apart_from_one_that_stood(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(old_base_before_the_move=4, u_old_base_still_waits=True)
        out = _run(tmp_path, serve(product), product, lines_repo, host_job="404")
        passed = next((line for line in out.splitlines()
                       if "PASS  knowledge-review[main-moved-raises-a-code-task]" in line), "")
        assert passed.endswith(f'before the move: "{product.u_main_request()} [{REASON_CODE_CHANGED}]"'), out

    def test_u_s_code_task_standing_before_the_move_is_answered_before_main_moves(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """KR-65 (decision 2026-11-23, part 3; `knowledge/note/89f4718a280b48d9916322dfe8a2b33d`): U's
        old-base task, left by the pair's dispatch, still stands when the leg would move main. Taken only
        after the analysis of the move, its verdict is about the moved code and nothing is left to raise —
        red on the right product. The leg waits for it the way it waits for the pair's verdicts."""
        product = Product(old_base_before_the_move=4, u_old_base_still_waits=True, standing_task_absorbs_the_move=True)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[main-moved-raises-a-code-task]" in out, out
        answered, moved = product.u_old_base_answered_at(), product.moved_at(MOVE_UNDER_U)
        assert answered is not None and moved and answered < moved[0], (answered, moved)
        assert _totals(out) == (len(MARKERS), 0, 0), out

    def test_u_s_code_task_never_answered_before_the_move_is_red_and_main_is_not_moved_under_it(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(old_base_before_the_move=4, u_old_base_still_waits=True, u_old_base_answers_on_dispatch=False)
        out = _run(tmp_path, serve(product), product, lines_repo)
        red = next((line for line in out.splitlines() if _RED["main-moved-raises-a-code-task"] in line), "")
        assert "U's code task standing before the move was not answered in 2 s" in red, out
        assert f"{product.u_old_base_request()} [{REASON_OLD_BASE}]" in red, red
        assert "PASS  knowledge-review[checked-on-main]" not in out, out

    def test_the_code_tasks_the_leg_reads_are_those_a_run_could_still_take(self) -> None:
        """The step's read of the store names two statuses and a task by the product's own words: a
        renamed one would read as «nothing stands» on every run."""
        query = _leg_statement("_KR_CODE_TASKS_OF")
        assert f'r.status IN ["{REQUEST_PENDING}", "{REQUEST_LEASED}"]' in query, query
        assert f'coalesce(r.task, "{KNOWLEDGE_REVIEW_TASK_CODE}") = "{KNOWLEDGE_REVIEW_TASK_CODE}"' in query, query

    @pytest.mark.requirement("R-KR-02", "R-KR-07")
    def test_an_hourly_sweep_between_the_analysis_and_the_leg_s_own_is_not_read_as_nothing_raised(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """Live 2026-10-09: the 08:00 tick raised U's code task and the old base right after the
        analysis; the leg counted «before» after it and read its own sweep's «already» as nothing."""
        product = Product(hourly_sweep_at_analysis=True)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[main-moved-raises-a-code-task]" in out, out
        assert "PASS  knowledge-review[old-base-queued]" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out

    def test_a_checkout_off_main_is_red_and_moves_nothing(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """An analysis of a local project reads the checkout: a commit made off main moves no main."""
        subprocess.run(["git", "-C", str(lines_repo), "checkout", "-q", "-b", "elsewhere"], check=True)  # noqa: S603, S607
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["main-moved-raises-a-code-task"] in out and "not on main" in out, out
        assert not product.analysed_at, "nothing moved, so nothing is analysed again"

    @pytest.mark.parametrize(("product", "red", "says"), [
        (Product(answer_u_main=False), "checked-on-main", "no verdict on main about"),
        # The live shape of 2026-10-24 with the task left unanswered: U holds a verdict already — its
        # old-base task's, on the code before the move — and that is not the code task's verdict.
        (Product(u_checked_before_reader=True, answer_u_main=False), "checked-on-main", "no verdict on main about"),
        (Product(held=("u-main",)), "checked-on-main", "main's journal reads it as held: "),
        (Product(checked_overlay_built=False), "other-code-is-raised", "was not built"),
        (Product(raise_on_checked_line=False), "other-code-is-raised", "no review was raised there"),
        (Product(answer_u_line=False), "other-code-is-reviewed",
         f"no verdict on {CHECKED_LINE} about"),
        (Product(u_checked="borrowed"), "other-code-is-reviewed",
         f"the review on {CHECKED_LINE} did not reach the reader"),
        (Product(u_checked="main-verified"), "other-code-is-reviewed",
         "labelled 'verified_on_code' — the review on"),
        (Product(u_checked="line-unchecked"), "other-code-is-reviewed",
         "labelled 'not_checked_on_code' on its own position there"),
    ], ids=["u-never-answered-on-main", "u-only-an-earlier-verdict-on-main", "u-held-on-main",
            "line-never-built", "line-not-raised",
            "line-never-answered", "reader-told-main-s-verification", "reader-told-verified-on-code",
            "reader-told-unchecked-there"])
    def test_a_checked_entry_not_reviewed_where_its_line_moved_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, red: str, says: str,  # noqa: ANN401
    ) -> None:
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED[red] in out and says in out, out
        # The checked-entry road stops at its first red. The decision step is not on that road — it
        # needs only U's position, which detection 0 writes with no reviewer at all — so it is still
        # judged, as the person's request is.
        road = MARKERS[:MARKERS.index(CARRY_MARKER)]
        for marker in road[road.index(f"knowledge-review[{red}]") + 1:]:
            assert marker not in out, (marker, out)
        # The carry and the quote steps need only U checked on main (KR-12, KR-13): judged once
        # `checked-on-main` passed.
        for marker in (CARRY_MARKER, QUOTE_MARKER):
            if red == "checked-on-main":
                assert marker not in out, (marker, out)
            else:
                assert f"PASS  {marker}" in out, (marker, out)
        assert f"PASS  {DECISION_MARKER}" in out, out
        assert f"PASS  {ROUTE_MARKER}" in out, out
        assert f"PASS  {READ_MARKER}" in out, out

    @pytest.mark.requirement("R-KR-53")
    @pytest.mark.parametrize(("product", "says", "warns"), [
        # With no request route the leg ALSO cannot lift the code window before the checked line's
        # verdict (KR-6), and says so as a declared warning rather than a second red. E's code task
        # is answered before its step, which then asks nothing (KR-8); the held entry's step asks for H on
        # its author's line, and declares the same refusal once more.
        (Product(ask="missing"), "answered HTTP 404", 2),
        (Product(ask="unmarked"), "U's open request was not marked", 0),
        (Product(settings_count_asked=False), "the settings page counts no request a person made", 0),
    ], ids=["no-route", "not-marked", "not-counted"])
    def test_a_person_s_request_not_taken_first_is_one_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, says: str, warns: int,  # noqa: ANN401
    ) -> None:
        """One red, and the road after it is still judged: the request is a side door, not the road."""
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["a-person-asks-first"] in out and says in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, warns), out

    @pytest.mark.requirement("R-KR-01")
    def test_a_code_task_taken_at_once_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """KR-6: the behaviour before it. A code task due the moment it is raised makes a day's
        series of commits a day's reviews of one entry — 33,6 % of five days' answers on stable were
        repeats of an entry already answered."""
        product = Product(code_window_seconds=0)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["a-code-task-waits-for-the-code-window"] in out, out
        assert "0 s after the commit that raised it" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    @pytest.mark.requirement("R-KR-53")
    def test_a_request_a_person_made_that_still_waits_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """Invariant 6 of the tracker: a request is outside the budget AND outside the wait. A wait
        a person cannot see reads as their request being ignored."""
        product = Product(asking_lifts_the_wait=False)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["asking-lifts-the-code-wait"] in out, out
        assert "a person asked for U and its code task still waits" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    @pytest.mark.requirement("R-KR-53")
    def test_a_request_answered_before_the_leg_reads_it_is_judged_by_its_deadline(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The live gate 2026-10-27: asked for outside the budget, U's code task was leased and
        answered within the second of the ask, and the leg, reading pending tasks only, found no row
        and called its own empty read an error. The deadline of the task the person asked for says
        whether the ask lifted the wait, whatever the task's status."""
        product = Product(asked_task="answered")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[asking-lifts-the-code-wait]" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out

    @pytest.mark.requirement("R-KR-53")
    def test_no_task_a_person_asked_for_is_a_declared_skip_not_an_error(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """An empty result is "none", not an error: cypher-shell prints nothing for it, and the leg
        once read only a header that never comes."""
        product = Product(asked_task="none")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "NOT checked: the store holds no code task for U a person asked for" in out, out
        assert "reading U's deadline failed" not in out, out
        assert _totals(out) == (len(MARKERS) - 1, 0, 1), out

    @pytest.mark.requirement("R-KR-53", "R-KR-20")
    @pytest.mark.parametrize(("product", "says"), [
        (Product(measure="missing"), "asking for the measurement answered HTTP 404"),
        (Product(measure="claims-a-set"), "the answer names another set than the health page runs (none)"),
        (Product(running_set=f"{PID}::knowledge-review-calibration/1", page_says_asked=False),
         "was asked for, and the health page does not say so"),
    ], ids=["no-route", "names-a-set-none-runs", "page-does-not-say-asked"])
    def test_a_measurement_asked_for_that_the_page_does_not_bear_out_is_one_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, says: str,  # noqa: ANN401
    ) -> None:
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["a-measurement-is-asked-for"] in out and says in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    @pytest.mark.requirement("R-KR-53", "R-KR-20")
    def test_a_running_set_asked_for_passes_and_says_so(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(running_set=f"{PID}::knowledge-review-calibration/1")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[a-measurement-is-asked-for]" in out, out
        assert "the running set is asked for" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out

    @pytest.mark.requirement("R-KR-53")
    def test_the_request_names_u_and_an_entry_nobody_raised(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product()
        _run(tmp_path, serve(product), product, lines_repo)
        # Twice, and both are deliberate: the person's-request step asks once (naming an entry
        # nobody raised, which must come back as not waiting), and the checked-line step asks again
        # to lift the code window off the review it just raised (KR-6) — six hours a gate cannot
        # wait. Only entries with an open request are marked, so the never-raised one is not here.
        assert product.asked == [product.fqn("U"), product.fqn("U")], product.asked

    def test_without_a_worker_main_s_code_task_is_still_judged(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(worker=False)
        out = _run(tmp_path, serve(product), product, lines_repo, host_job="503")
        assert "PASS  knowledge-review[main-moved-raises-a-code-task]" in out, out
        assert ("WARN  knowledge-review[checked-on-main], [other-code-is-raised], [other-code-is-reviewed] "
                "NOT checked: section 15d found no host worker (HTTP 503)") in out, out
        # Two passes for the other line — the one that records it and the one after the leg's read (KR-20).
        assert not product.passed_at[2:], "no second line is cut for a review nobody can answer"

    def test_without_the_fixture_s_host_side_nothing_moves_and_it_says_so(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        head = subprocess.run(  # noqa: S603, S607
            ["git", "-C", str(lines_repo), "rev-parse", "main"], check=True, capture_output=True, text=True,
        ).stdout
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo, host_side=False)
        assert ("WARN  knowledge-review S-4 with a checked entry NOT checked: "
                "SMOKE_REVIEW_LINES_HOST_PATH is unset") in out, out
        assert "knowledge-review[main-moved-raises-a-code-task]" not in out and not product.analysed_at, out
        assert subprocess.run(  # noqa: S603, S607
            ["git", "-C", str(lines_repo), "rev-parse", "main"], check=True, capture_output=True, text=True,
        ).stdout == head

    def test_a_reader_on_other_code_told_u_was_verified_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(u_other="verified")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["other-code-reader-is-not-told-verified"] in out and "'verified_on_other_code'" in out, out

    def test_the_writer_reports_the_tree_its_entries_were_written_on(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """BR-3.1, and the live red of 2026-12-09 (defect 064ccd252): a REST write that reports no tree
        gets its point only after `anchor_points.NO_READING_GRACE` (10 minutes), and an anchor with no
        point is given to its own line only — the reader of the line cut from that same commit was
        handed nothing at all ("U did not arrive at all"), though the fork WAS that observation and
        main had not moved yet. The write states its tree, as the `knowledge-tree` hook does."""
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[other-code-reader-is-not-told-verified]" in out, out
        assert product.fqn("U") in product.readings, (product.calls, product.readings)

    def test_the_reader_is_asked_before_the_quiet_window_lets_u_be_reviewed(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """U's code task — the old base's — waits only the entries' quiet window
        (`claim_reviews._not_before`), and the dispatch runs every two minutes: asked after the
        window, the reader may meet U already checked (live 2026-10-24, eleven seconds apart). Asked
        before the sweep that follows the window, it cannot — the product's own window builds the
        step's subject."""
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[other-code-reader-is-not-told-verified]" in out, out
        assert product.other_read_at and len(product.swept_at) >= 3, (product.other_read_at, product.swept_at)
        assert product.other_read_at[0] < product.swept_at[2], "the reader was asked after the pair's sweep"

    def test_u_checked_before_the_reader_asked_is_declared_not_judged(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """When 16zg begins after the quiet window, the product may rightly have checked U already:
        `verified_on_other_code` is then the true answer, and the unchecked reader has no subject."""
        product = Product(u_checked_before_reader=True)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "SKIP  knowledge-review[other-code-reader-is-not-told-verified]" in out, out
        assert "NOT verified on this run" in out, out
        assert _RED["other-code-reader-is-not-told-verified"] not in out, out
        assert _totals(out) == (len(MARKERS) - 1, 0, 0), out

    @pytest.mark.parametrize("checked", [False, True], ids=["unchecked", "checked-first"])
    def test_a_reader_on_other_code_told_u_holds_on_this_code_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, checked: bool,  # noqa: ANN401
    ) -> None:
        """The line's code differs from any code U can have been checked on, so `verified_on_code`
        there is a lie whoever checked U — the skip above never covers it."""
        product = Product(u_other="verified-here", u_checked_before_reader=checked)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["other-code-reader-is-not-told-verified"] in out and "'verified_on_code'" in out, out
        assert _totals(out)[1] == 1, out


class TestWhatIsNotAsked:
    def test_no_docker_is_declared_not_judged(self, tmp_path: Path, serve: Any, lines_repo: Path) -> None:  # noqa: ANN401
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo, docker=False)
        assert "WARN  knowledge-review NOT checked: no docker on this host" in out, out
        assert "SKIP  knowledge-review verdicts — no docker on this host" in out, out
        assert _totals(out) == (0, 0, 1) and not product.entries, out

    def test_switched_off_asks_nothing(self, tmp_path: Path, serve: Any, lines_repo: Path) -> None:  # noqa: ANN401
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo, switch="0")
        assert "SKIP  knowledge-review leg (SMOKE_KNOWLEDGE_REVIEW_LEG=0)" in out, out
        assert _totals(out) == (0, 0, 0) and not product.calls, out

    @pytest.mark.requirement("R-KR-58")
    @pytest.mark.parametrize(("product", "says"), [
        (Product(decision="still-waiting"), "code task(s) still wait for a reviewer"),
        (Product(decision="not-closed"), "was not closed with its cause"),
        (Product(decision="reader-told-holding"), "a reader of reporting/service.py on main is told"),
    ], ids=["task-still-waits", "standing-one-left-to-rot", "reader-told-it-holds"])
    def test_a_decision_still_reviewed_against_code_is_one_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path, product: Product, says: str,  # noqa: ANN401
    ) -> None:
        """Invariant 3 live: a decision takes no code task, the standing one is closed with its
        cause, and its reader is told the code moved — never that review found the entry holding."""
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["a-decision-is-not-re-reviewed"] in out and says in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out


class TestTheQuietWindow:
    def test_the_pair_s_sweep_waits_out_the_window_after_the_last_write(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """Swept earlier, the entries are not quiet and nothing is compared: the red on the stand."""
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo, quiet="1")
        assert _totals(out)[1] == 0, out
        assert product.swept_at[2] - max(product.written_at) >= 1, (product.swept_at, product.written_at)

    def test_the_leg_waits_the_window_the_product_keeps(self) -> None:
        """One number on two sides: the leg's default is `claim_reviews.DEFAULT_QUIET_WINDOW`."""
        found = re.search(r"^KR_QUIET_WINDOW_S=(\d+)$", LEG.read_text(encoding="utf-8"), re.MULTILINE)
        assert found, "the leg no longer declares KR_QUIET_WINDOW_S"
        assert int(found[1]) == int(DEFAULT_QUIET_WINDOW.total_seconds())

    def test_the_leg_reads_the_code_window_the_product_keeps(self) -> None:
        """One number on two sides (KR-6): the leg's own is `DEFAULT_CODE_QUIET_WINDOW`. The leg
        cannot wait six hours out, so it reads the deadline the sweep wrote — and then the two
        numbers must agree, or the step judges a window nobody ships."""
        found = re.search(r"^KR_CODE_QUIET_WINDOW_S=(\d+)$", LEG.read_text(encoding="utf-8"), re.MULTILINE)
        assert found, "the leg no longer declares KR_CODE_QUIET_WINDOW_S"
        assert int(found[1]) == int(DEFAULT_CODE_QUIET_WINDOW.total_seconds())

    def test_the_leg_waits_for_a_sweep_as_long_as_the_product_lets_it_run(self) -> None:
        """A sweep inside its activity's allowance is not late: the leg's default is that allowance."""
        found = re.search(r"^KR_SWEEP_BUDGET_S=(\d+)$", LEG.read_text(encoding="utf-8"), re.MULTILINE)
        assert found, "the leg no longer declares KR_SWEEP_BUDGET_S"
        assert int(found[1]) == CLAIM_REVIEW_SWEEP_BUDGET_S

    def test_the_reasons_the_leg_reads_are_the_product_s(self) -> None:
        """The leg asks the health row by reason name; a renamed reason would read as zero forever."""
        leg = LEG.read_text(encoding="utf-8")
        for reason in (
            REASON_CODE_CHANGED, REASON_CODE_CAUGHT_UP, REASON_BORROWED, REASON_SIMILAR_ENTRY, REASON_OLD_BASE,
        ):
            assert f'"$row" {reason})' in leg, reason

    def test_the_code_task_a_move_of_main_raises_is_judged_by_no_reason_name(self) -> None:
        """KR-66: which reasons raise a code task is the product's to say. The step that judges the task
        after the move reads none of them — only `a-save-raises-no-code-check` and the old base's count
        ask the health row by name inside it."""
        step = LEG.read_text(encoding="utf-8").split("\n_kr_checked_entry() {\n", 1)[1].split("\n}\n", 1)[0]
        judged = step.split("_kr_code_window_waits", 1)[0]
        assert "knowledge-review[main-moved-raises-a-code-task]" in judged
        assert re.findall(r'_kr_raised "\$row" (\w+)', judged) == [REASON_OLD_BASE, REASON_OLD_BASE], judged


@pytest.mark.requirement("R-KR-07")
class TestWhatAgentsReadGoesFirst:
    """KR-9 on the road the product runs: the hook's delivery and render report, the access
    aggregate's own rollup, a sweep — and the weight that reaches U's standing request: nothing for
    a delivery reported only by name (the control, on the same request), at least one once U is
    reported whole, and the settings page's count. One defect per hop, one red."""

    def test_the_road_reaches_the_request_and_the_page(self, tmp_path: Path, serve: Any, lines_repo: Path) -> None:  # noqa: ANN401
        product = Product()
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert f"PASS  {READ_MARKER}" in out, out
        u = product.fqn("U")
        [(_, named), (_, whole)] = product.rendered
        assert (named.get("named"), named.get("whole")) == (u, None), "first U reported by name only"
        assert (whole.get("whole"), whole.get("named")) == (u, None), "then U shown whole"
        assert {named["delivery_id"], whole["delivery_id"]} <= set(product.delivery_ids), (
            "each report names a delivery the road recorded"
        )
        assert named["delivery_id"] != whole["delivery_id"], "two readings, two deliveries"
        assert "U reported by name weighed 0" in out, out
        log = (tmp_path / "docker.log").read_text()
        assert log.count(f"schedule trigger --schedule-id {ROLLUP_KNOWLEDGE_ACCESS_SCHEDULE_ID}") == 2, log  # noqa: PLR2004

    @pytest.mark.parametrize(("defect", "says"), [
        ("lost", "did not reach the access aggregate"),
        ("unweighed", "its standing request weighs 0"),
        ("named-weighs", "reported only by name, and its standing request weighs 1"),
        ("page-silent", "the settings page counts none read"),
        ("kinds-not-said", "the settings page does not say what waits by kind"),
        ("all-code", "a pair task stands, and the settings page says waiting_pairs=0"),
        # KR-66: the page is held to the pairs the store holds waiting, so the half «with a pair» sees it.
        ("all-pairs", "1 pair task(s) wait in the store, and the settings page says waiting_pairs=3 of 3 waiting"),
        ("kinds-off", "the settings page says 3 wait, and 2 code tasks and 2 pairs"),
    ])
    def test_each_hop_broken_is_red_on_its_own(
        self, tmp_path: Path, serve: Any, lines_repo: Path, defect: str, says: str,  # noqa: ANN401
    ) -> None:
        product = Product(read_defect=defect)
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert _RED["what-agents-read-goes-first"] in out and says in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), "one defect, one red; nothing else moves"

    def test_pairs_a_dispatch_answered_before_the_leg_read_the_store_are_not_judged(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """Live 2026-11-23: the dispatch that fires every two minutes took and answered the pairs inside
        the sweep that raised them, and the page — read after the sweep — rightly said none waits: a red
        on a product that was right. No reading of the store finds a pair waiting, so the half is neither
        green nor red, and says when the pairs were raised and answered."""
        product = Product(tick_after_readings=0)
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert _RED["what-agents-read-goes-first"] not in out, out
        assert (f"WARN  {READ_MARKER} with a pair standing NOT judged: no reading of the store found a pair "
                "waiting and unchanged across a reading of the settings page — the pairs, as the store holds "
                f'them: "answered raised {PAIR_RAISED_AT} answered {PAIR_ANSWERED_AT}"') in out, out
        assert ("splits what waits by kind with U's code task standing — with a pair standing it was not "
                "judged on this run") in out, out
        assert _totals(out) == (len(MARKERS), 0, 1), out

    def test_a_pair_a_dispatch_answers_as_the_sweep_ends_was_read_while_the_sweep_ran(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The moment is looked for from the start of the sweep: the pair stood while it ran, and the
        leg read the store and the page then. Read only after the sweep's end, the page says none
        waits — the red of 2026-11-23."""
        product = Product(tick_as_the_sweep_ends=True)
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert "splits what waits by kind with a pair standing and with U's code task standing" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out

    def test_a_pair_the_sweep_raises_last_is_read_once_the_sweep_is_over(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(pairs_raised_as_the_sweep_ends=True)
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert "splits what waits by kind with a pair standing and with U's code task standing" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out

    def test_the_half_with_u_s_code_task_is_judged_when_the_half_with_a_pair_is_not(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(tick_after_readings=0, read_defect="all-pairs")
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert f"WARN  {READ_MARKER} with a pair standing NOT judged" in out, out
        assert (_RED["what-agents-read-goes-first"] in out
                and "U's code task stands, and the settings page says waiting_code=0" in out), out
        assert _totals(out) == (len(MARKERS) - 1, 1, 1), out

    def test_a_page_that_counts_fewer_pairs_than_wait_in_the_store_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """Two pairs wait and the page counts one of them as a code task: «at least one pair» and the
        sum both hold, so only the store's own count sees it."""
        product = Product(pairs=2, read_defect="pairs-short")
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert _RED["what-agents-read-goes-first"] in out, out
        assert "2 pair task(s) wait in the store, and the settings page says waiting_pairs=1 of 4 waiting" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    def test_a_pair_answered_between_two_readings_of_the_store_is_read_again(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """A run answered one of two pairs between the leg's reading of the store and its reading of
        the page: the page rightly says one where the store had said two. The second reading of the
        store differs from the first, so that page is judged by nothing and all three are read again."""
        product = Product(pairs=2, tick_after_readings=1)
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert "splits what waits by kind with a pair standing and with U's code task standing" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out
        assert product.pair_readings == 4, "two readings that differed, then two that agreed"  # noqa: PLR2004

    def test_a_store_that_never_settles_is_read_a_bounded_number_of_times_and_not_judged(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        found = re.search(r"^KR_PAIR_REREADS=(\d+)$", LEG.read_text(encoding="utf-8"), re.MULTILINE)
        assert found, "the leg no longer declares KR_PAIR_REREADS"
        product = Product(pairs=2, pairs_never_settle=True)
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert f"WARN  {READ_MARKER} with a pair standing NOT judged" in out, out
        assert _RED["what-agents-read-goes-first"] not in out, out
        # Two looks — one while the sweep ran, one after it — of as many tries, two readings a try.
        assert product.pair_readings == 2 * int(found[1]) * 2, product.pair_readings

    def test_the_pairs_the_leg_holds_the_page_to_are_those_the_page_s_own_statement_counts(self) -> None:
        """One rule on two sides (KR-66): the statuses and the task the leg's read of the store names
        are read off the statement the settings page's queue runs, with the values it is handed."""
        asked: list[tuple[str, dict[str, Any]]] = []

        class _Store:
            async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
                asked.append((cypher, params))
                return []

        asyncio.run(knowledge_review_queue(typing.cast("Any", _Store()), project_id=PID))
        cypher, params = asked[0]
        (statuses,) = re.findall(
            r"MATCH \(r:ClaimReviewRequest\) WHERE r\.project_id = \$pid AND r\.status IN \[([^\]]+)\]", cypher,
        )
        waiting = [params[name.strip().removeprefix("$")] for name in statuses.split(",")]
        (pair,) = re.findall(r"count\(CASE WHEN r\.task = '(\w+)' THEN 1 END\) AS waiting_pairs", cypher)

        query = _leg_statement("_KR_PAIRS_WAITING")
        assert "r.status IN [" + ", ".join(f'"{status}"' for status in waiting) + "]" in query, query
        assert f'r.task = "{pair}"' in query, query

    def test_with_nothing_standing_after_its_own_move_it_says_so_and_judges_nothing(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """Main moved and no code task stood for U: nothing to weigh, and the red for it is
        `main-moved-raises-a-code-task`'s — a declared skip here, not a second red."""
        product = Product(raise_on_main_move=False)
        out = _run(tmp_path, serve(product), product, lines_repo)

        assert f"WARN  {READ_MARKER} NOT checked: main moved under U and no request of U's stands (0)" in out, out
        assert _RED["what-agents-read-goes-first"] not in out, out
        assert not product.rendered, "nothing was reported for a request that does not stand"

    def test_the_leg_rolls_up_the_schedule_the_product_runs(self) -> None:
        found = re.search(r'^KR_ROLLUP_SCHEDULE="([^"]+)"$', LEG.read_text(encoding="utf-8"), re.MULTILINE)
        assert found, "the leg no longer declares KR_ROLLUP_SCHEDULE"
        assert found[1] == ROLLUP_KNOWLEDGE_ACCESS_SCHEDULE_ID


@pytest.mark.requirement("R-KR-09")
class TestWhichTierAnswered:
    """KR-8, KR-65. A review asks each task of the tier its kind names: a PAIR of the short call — one
    model, no tools, over the two texts — and every CODE task of the agent in the line's checkout. So
    these are the defects:

    - a verdict that does not say which tier answered leaves a reader unable to tell them apart;
    - a pair answered by the agent, or a code task answered by the short call.
    """

    def test_a_pair_verdict_that_names_no_tier_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(pair_tier="")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["short-call-answered"] in out and "names no tier" in out, out
        assert "PASS  knowledge-review[verdict-reached]" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    # NOT pinned here: a verdict that APPLIED ITSELF — the live case of 2026-10-21, where the mark
    # applied the moment it was recorded (no second opinion configured, the shipped default) and left
    # `/knowledge-review/proposals`, the only road the first version of this step read. The product
    # fix carries the tier on the JOURNAL too, which an applied verdict keeps; since KR-32
    # `_kr_first_tier` reads the journal alone, where a held verdict is a row too. Reproducing it here
    # needs the fake to start with the pair already applied, and that state makes the fixture's own
    # overlay step red — one violation, two reds, which this leg forbids. So the case is held by the live gate and by
    # `tests/unit/test_graph_service/test_a_journal_row_names_the_tier_that_answered_it.py`, not here.

    def test_a_pair_answered_by_the_agent_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """Nothing should escalate a pair: the agent's checkout adds nothing to two texts."""
        product = Product(pair_tier="agent")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["short-call-answered"] in out and "is the short call's and has no second tier" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    def test_e_s_code_task_answered_by_the_short_call_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """KR-65: every code task is the agent's, so a first code answer of the short call is a worker
        older than the route, or the route broken."""
        product = Product(e_tier="short")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["code-tasks-answered-by-the-agent"] in out, out
        assert "code task of E on main was the short call's" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    def test_another_entry_s_code_task_answered_by_the_short_call_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The two-tier route answered U and A by the short call and E — the one task it could not
        settle — by the agent: judging E alone would pass it. U's code answers say `short` here."""
        product = Product(code_tier="short")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["code-tasks-answered-by-the-agent"] in out, out
        assert "code task of U on main was the short call's" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    def test_e_s_code_task_that_never_comes_back_is_red(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """A code task asked and never answered: the request is spent and nothing marks the entry."""
        product = Product(answer_e=False)
        out = _run(tmp_path, serve(product), product, lines_repo, host_job="200")
        assert _RED["code-tasks-answered-by-the-agent"] in out and "no verdict on main about" in out, out
        assert product.fqn("E") in product.named_for_review, "a task not answered yet is asked for"
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    def test_a_check_completed_from_git_after_the_agent_answered_is_not_the_answer(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The live gate of 2026-10-24: the agent answered E at 18:03:45Z, main had moved under that
        answer before it was recorded, and the sweep at 18:05:00Z completed its check from git — a
        journal row of tier `measured`, newer than the answer (KR-14). The step read the newest row
        and reported the short call as having settled E. A completion rewrites the verdict another row
        applied and answers nothing. And E's answer was already there, so nothing is asked again."""
        product = Product(e_journal=("measured",))
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[code-tasks-answered-by-the-agent]" in out, out
        assert product.fqn("E") not in product.named_for_review, product.named_for_review
        assert _totals(out) == (len(MARKERS), 0, 0), out

    def test_a_later_code_task_the_short_call_settled_is_not_the_first_answer(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """An applied answer writes into E's position the code its quotes lie in (KR-13), so a later
        code task about E is shown the method and the short call may settle it rightly (live
        2026-10-24, 18:10:11Z). The step's subject is the task asked on the position as planted."""
        product = Product(e_journal=("measured", "short", "measured"))
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[code-tasks-answered-by-the-agent]" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out

    def test_a_first_answer_by_the_short_call_is_red_whatever_follows_it(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        """The control of the two above: reading past the rows that answer nothing, and past later
        tasks, must not read past the answer the step is about."""
        product = Product(e_tier="short", e_journal=("measured", "agent"))
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["code-tasks-answered-by-the-agent"] in out, out
        assert "code task of E on main was the short call's" in out, out
        assert _totals(out) == (len(MARKERS) - 1, 1, 0), out

    @pytest.mark.parametrize("e_journal", [("measured",), ()], ids=["a-later-row", "the-first-answer-alone"])
    def test_a_pair_task_about_e_answered_first_is_not_its_code_task(
        self, tmp_path: Path, serve: Any, lines_repo: Path, e_journal: tuple[str, ...],  # noqa: ANN401
    ) -> None:
        """A pair task is only ever the short call's, and the live run answered the pairs a minute
        before E's code task. Had the short call found that E disputes U, the oldest row about E would
        be the pair's — `short` — whatever rows follow E's own answer."""
        product = Product(e_pair="disputes", e_journal=e_journal)
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert "PASS  knowledge-review[code-tasks-answered-by-the-agent]" in out, out
        assert _totals(out) == (len(MARKERS), 0, 0), out


class TestTheRouteStepReadsTheJournalAsTheProductWritesIt:
    """The route step tells an answer to a code task from every other journal row by the
    `still_holds` its verdict carries. That rests on what the product writes, so the fake's rows are
    checked against the product here (`a-fixture-standing-in-for-another-component-s-output-…`)."""

    def test_a_code_answer_always_says_whether_the_entry_holds(self) -> None:
        assert _code_problem(CODE_ANSWER) == "", _code_problem(CODE_ANSWER)
        assert _code_problem({**CODE_ANSWER, "still_holds": ""}), "a code answer without `still_holds` is accepted"

    def test_a_pair_answer_never_does(self) -> None:
        assert _pair_problem(PAIR_ANSWER) == "", _pair_problem(PAIR_ANSWER)
        assert _pair_problem({**PAIR_ANSWER, "still_holds": HOLDS}), "a pair answer carrying `still_holds` is accepted"

    def test_a_check_completed_from_git_answers_nothing(self) -> None:
        verdict = _measured_verdict()
        assert "measured" in verdict and "still_holds" not in verdict, verdict


class TestThePairClosedAtItsLease:
    """KR-65, decision 2026-11-23 part 1 (`knowledge/note/c6b2e892f3914de08dccebfeaa6c30cf`): when A's own
    code task is answered "outdated" before the pair «B replaces A» is leased, the queue closes the pair
    with `CAUSE_DISMISSED` (R-KR-49) and no model is asked about it — the right product. The pair's two
    markers read how the pair task ended before they judge."""

    @pytest.mark.parametrize("unfinished_reads", [0, 1])
    def test_a_pair_closed_because_a_was_set_aside_is_not_judged_by_either_marker(
        self, tmp_path: Path, serve: Any, lines_repo: Path, unfinished_reads: int,  # noqa: ANN401
    ) -> None:
        product = Product(pair_closed="dismissed", pair_reads_before_closure=unfinished_reads)
        out = _run(tmp_path, serve(product), product, lines_repo)
        for marker in ("short-call-answered", "superseded-carries-the-reviewer-s-words"):
            warned = next((line for line in out.splitlines()
                           if line.startswith(f"WARN  knowledge-review[{marker}] NOT judged")), "")
            assert product.pair_request() in warned and CAUSE_DISMISSED in warned, (marker, out)
            assert "2026-11-23T11:05:01Z" in warned, warned
        assert _totals(out) == (len(MARKERS) - 2, 0, 2), out

    def test_a_pair_closed_for_another_cause_is_red_as_before(
        self, tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401
    ) -> None:
        product = Product(pair_closed="other")
        out = _run(tmp_path, serve(product), product, lines_repo)
        assert _RED["short-call-answered"] in out and _RED["superseded-carries-the-reviewer-s-words"] in out, out
        assert "NOT judged" not in out, out
        assert _totals(out) == (len(MARKERS) - 2, 2, 0), out

    def test_the_cause_the_leg_excuses_is_the_one_the_product_writes(self) -> None:
        leg = LEG.read_text(encoding="utf-8")
        assert f'KR_CAUSE_DISMISSED="{CAUSE_DISMISSED}"' in leg, "the leg's cause drifted from the product's"

    def test_the_pair_tasks_the_leg_reads_name_their_other_entry_status_end_and_cause(self) -> None:
        query = _leg_statement("_KR_PAIR_TASKS_OF")
        assert 'r.task = "pair"' in query and "r.entry_fqn = $entry" in query, query
        for name in ("r.other_entry_fqn", "r.status", "r.obsoleted_at", "r.cause"):
            assert name in query, (name, query)
