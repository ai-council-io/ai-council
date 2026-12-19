"""Requests for knowledge review: what changed since an entry's position was checked (ADR-195, KC-2.3).

## What it does not do

- It reviews nothing. It RAISES requests; taking them, the reviewer's job and applying its verdict are
  the orchestrator's and rag-service's (KC-2.4, KC-2.7).
- It does not review ticket history (R-KR-46, KC-D7): an entry a machine distilled from a ticket tells
  how the system developed, not how it is now, so `reviewable` leaves out every entry whose provenance
  says so — in every detection, and in the queue that hands requests to the reviewer.
- A save or an edit is not a reason to check an entry against code (KC-D7, R-KR-01): an entry is
  written from a working tree, often before its line holds the work it describes. Detection "saved
  and never checked" is gone, and so is "edited since checked" (KC-2.19) — the edit leaves review's
  marks to say they are about an earlier version of the text; a saved or edited entry's comparison
  with its neighbours is KC-2.20's, and an entry nobody ever checked is the old base's (detection 3),
  asked only once its line's code is at least as new as its text. Requests those retired detections
  raised are closed with their cause.
- The old base is queued by how often agents were handed each entry over its life, not by how often
  they are handed it now; and only on base lines — a branch's entry is checked when its branch merges.
- It does not review what review already set aside (R-KR-49): an entry marked outdated, or replaced
  on the line, is not raised again until its text changes (`dismissed`).
- It does not serve a line nobody works on (KR-16, `Serving`, `branches.worked_on` — the overlay
  refresh's own rule and window): a line nobody asked about or read on inside the activity window (KR-20:
  the read path stamps ``reader_seen_at``) that is still at the tip it was first recorded at (KR-19: a
  release line, a branch just cut) or has no commit inside the window, or no live line at all, gets no
  task of any detection and no pair; what stands there is closed with `CAUSE_LINE_INACTIVE`, a person's
  request excepted. Its positions stay — they are the memory of what was checked — and the first pass
  after work on it resumes (a commit, an ask, a read) raises what differs.
- A position whose check holds no code is never asked about by a code task: there is no code to
  compare it with, and an edit of its entry is no reason since KC-2.19. An entry bound to a whole
  part of the code gets one — the files under its bindings (R-KR-57); one bound to nothing, or a
  position a verdict wrote with no code before R-KR-57, keeps none until its next verdict.
  Checking a claim's names against the changed LINES needs the diff's text, and that is not built.
- An entry that names code is measured by that code alone: a change elsewhere in the file or the
  directory it is also bound to raises nothing (R-KR-57 — measured, 1 079 entries in 14 days on
  the largest base the other way). A file added under a directory after its entry was positioned is
  not in the position, and a binding added to an entry whose position already holds files is taken
  with its next text.
- Since KR-13 a position's check also holds the code its verdict QUOTED — the narrowest symbol each
  placed quote lies in, or a file measured whole (`claim_application`) — so a move of the code a
  verdict stands on raises its review, and the carry (KR-12) answers it while the quote is still
  there. A quote at the module level of a parsed file, in a file the line does not hold, or recorded
  by a worker older than KR-13 adds nothing; the request counts it (``grounds_unanchored``).
- It does not complete a check its line outran (KR-14): a verdict recorded after the line left the
  commit checked names its code `UNKNOWN_FINGERPRINT`, and the orchestrator's pass completes it from
  git BEFORE this sweep runs (`claim_measuring`). What stays unknown is spelled ``!`` in the state a
  request is keyed by (`code_signature`, `claim_measure.awaiting_comparison`) — never glued to
  unmeasured code (``?``) and never the state an answered request was raised on, so the remainder is
  raised and offered to the carry rather than found «already» answered for good.
- A branch whose overlay was never built has no code of its own in the graph, so what it changed is
  not seen until the overlay is (detection 2).
- A state that changes and then changes BACK before its request is taken leaves the request
  standing. It costs one review, which confirms the position.
- It writes no position for the code an entry was written on (detection 0) where the graph does not
  hold the line's code — a branch whose overlay was never built, a line whose commit is unknown — nor
  for history: ticket history (R-KR-46) and changelogs, which record what a task did on a date and
  are outdated by the next commit by construction. It cannot tell the code at the moment of writing
  from the code at the first sweep after it: a change that reached the line in between is part of
  what the entry is measured from, and raises nothing.
- Detection 0 takes at most `BASELINE_ENTRIES_PER_PASS` entries a pass: an old base ten times the
  largest measured one gets its positions over several hourly passes, and its code moving meanwhile
  raises nothing for the entries not reached yet.
- Merged and deleted lines are not swept for their own positions: a merged line's positions are read
  on the line it was merged into and judged there (detection 2).
- Right after a merge the target reads the merged branch's overlay on top of its own code — the
  layered read (`visibility.read_layers`) — so a merged position compares equal until the target is
  analysed again without that overlay. Only then does a merge that resolved the code differently
  raise its review.
- It carries no verdict itself and offers only one kind of shift to the carry (KR-12): an own
  position's code change alone, over the text its verdict read, outside the symbols that verdict read
  (`claim_carry.carry_candidate`). A borrowed position, a divergence the line's code caught up with,
  work that has not landed, the old base and a pair are asked of the model as before; so is every
  shift while the project's holdouts disagree with the carry (`claim_carry.carry_paused`). A state
  already raised is offered once, when raised: what a raise writes, it writes on create only.

## What it does

Review is raised by STATE, not by events (ADR-195, amendment "triggers are state"): a sweep compares
what each position was checked on — the entry's `content_hash` and the fingerprints of its code — with
what is there now, and raises a request under the key of the state it found.

0. **The code an entry was written on** (KC-2.20, R-KR-02): an entry of a line's own — anchored on it,
   or on a branch merged into it where it has no position — gets a position with no verdict holding
   the functions and classes it refers to (its `DOCUMENTS` and the names in its text that resolve to
   one symbol on the line), the files no parser reads it documents (R-KR-56), and their fingerprints
   there — or, when that is nothing, the files under the whole parts of the code it is bound to: a
   source file, a module, a directory, a package (`claims.stand_in_code`, R-KR-57). Nothing is
   raised for it: a save is no reason (R-KR-01). When that code moves later, detection 1 asks about
   it with the diff from the commit it was written on.
1. **Own positions** of every active line: the code the position was checked on moved on its own line
   (R-KR-02, R-KR-04), or a divergence found on code older than the entry meets newer code there.
2. **Borrowed positions**: a position a line reads from ANOTHER line — one merged into it (R-KR-03), or
   an ancestor's, for an entry anchored to code the line's overlay changed (R-KR-02) — checked against
   this line's code. The request is for this line.
3. **The old base** (KC-3.1, R-KR-07): a live entry of a base line no review has given a verdict there,
   at a line commit no older than its last edit — checked against the code as it is, with no diff
   (KC-D7). The most delivered first, `OLD_BASE_ENTRIES_PER_PASS` a pass. One request per text, ever:
   an answered, refused or closed one is not raised again until the text changes. A HELD entry (HK-D25) is
   asked here too, and only here: the verdict on the base line is what settles its hold
   (`claim_application.settle_hold`). Never delivered, it weighs nothing and waits behind the delivered ones.

Every request of every detection carries a WEIGHT — how often the hook showed agents its entry whole or
quoted lately (KR-9) — raised with it (`_weighed`) and rewritten on every standing request each pass
(`_reorder_delivered`); the queue takes the weighed first, a change before the backlog among them
(`claim_review_queue._ORDER`).

A request detection 1 raises for a code change alone, outside what the position's verdict read, is
marked for the carry (KR-12, `_carried`): ``carry = candidate`` — the orchestrator reads its quotes
again and graph-service writes the verdict on the new commit with no model (`claim_carrying`) — or,
for one in ten by its key, ``carry = holdout``: an ordinary code task whose answer is compared with the
verdict it held out (``carry_agreed``), which keeps the carry measured on the live flow.

Each of them is a CODE task (KC-2.19, R-KR-50): the reviewer is handed the diff of what changed — the
old base excepted, whose entry nothing changed under: there it reads the code itself. A PAIR
task — a newer entry resembling another of its line — is raised by `raise_pair_reviews`, for the
entries `claim_pairs.entries_to_pair` lists: those of a line's own written, edited or merged in since they were
last compared there (an edge `PAIR_SCANNED` holds the text compared). Which entries resemble one is
the vector index's to say — the orchestrator asks it — and which of them the line can see, and how
many are asked about, is `claim_pairs.raise_pair_candidates`'s.

A pending request review no longer takes — for ticket history, raised only by a retired detection, or
about an entry review set aside on its line since (R-KR-49) — is closed by the same pass with its
cause (`closed`); the queue closes the same at lease, for what is leased before the next pass.

The key is "entry, line incarnation, the entry's content_hash, the code signature" — for a pair, the
other entry and its content_hash take the code's place — so the same state seen twice is the same
`:ClaimReviewRequest` (R-KR-05), and a review's own writes, which move neither an entry's text nor any
code, leave nothing to raise (R-KR-06). A newer state of the same entry on the same line obsoletes the
pending request of an older one — of the same subject: a code task the older code task, a pair the
older state of the same pair — and `not_before` holds a request back until the entry has been quiet
for the window — a series of edits is one review (R-KR-01).
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, TypeVar

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.graph_labels import base_entity_mark
from ai_council_shared.knowledge_review import ENTRY_MAX_CHARS, code_predates_claim
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from ai_council_shared.telemetry.identifiers import safe_identifier

from graph_service.domain import branches, claim_line_text, described_commit, visibility
from graph_service.domain.claim_carry import (
    CARRY_CANDIDATE,
    CARRY_HOLDOUT,
    CarryAgreement,
    CarryCandidate,
    carry_agreements,
    carry_candidate,
    carry_paused,
    holdout,
)
from graph_service.domain.claim_line_text import (
    LINES_BY_FQN_CYPHER,
    ReviewLine,
    line_scope,
    line_text_scope,
    on_the_line_s_text,
)
from graph_service.domain.claim_measure import awaiting_comparison
from graph_service.domain.claims import (
    KINDS_NOT_CHECKED_BY_CODE,
    UNKNOWN_FINGERPRINT,
    BaselineRow,
    CodeCheck,
    StoredClaim,
    checked_on_code,
    code_checks_kind,
    entity_identity,
    entry_positions,
    fingerprints_on_line,
    line_layers,
    names_in_text,
    resolve_names_on_line,
    stand_in_code,
    stored_claim,
    whole_part_bound,
    write_baseline_positions,
)
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.file_scope import holders_of
from graph_service.domain.knowledge.revision_select import REVISED_TEXT
from graph_service.domain.provenance import PROVENANCE_SOURCE, SOURCE_DISTILL
from graph_service.domain.uncommitted import OverdueWork, awaits_its_work, landed_work

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

    from graph_service.repository import Neo4jRepository

REQUEST_LABEL = "ClaimReviewRequest"
STATE_LABEL = "KnowledgeReviewState"
REQUEST_PENDING = "pending"
REQUEST_OBSOLETE = "obsolete"
#: Taken by a review run until ``lease_until``; an expired lease is pending again
#: (`claim_review_queue`, KC-2.4).
REQUEST_LEASED = "leased"
#: The reviewer's verdict is stored on the request — a PROPOSAL until the quality loop (KC-2.6)
#: and the applier (KC-2.7) act on it. The state's key is unchanged, so the sweep finds it
#: already requested and does not raise it again.
REQUEST_ANSWERED = "answered"
#: The reviewer declined instead of answering; the cause is named and nothing is applied
#: (R-KR-41). Closed for this state: a new state of the entry or its code raises a new request.
REQUEST_REFUSED = "refused"
#: The reviewer answered, for this entry, that it could not review it — with its reason.
REQUEST_COULD_NOT_REVIEW = "could_not_review"
#: The run failed for this request on every attempt it was given.
REQUEST_FAILED = "failed"

#: What became of an answered verdict — the request's ``application`` (KC-2.7,
#: `claim_application`). Absent until the applier judged it.
APPLICATION_APPLIED = "applied"
#: Held: the project's second opinion did not confirm it (R-KR-51, KC-2.18); nothing written, and
#: ``held_because`` names every reason. Nobody applies it — not the applier, not a person (KR-32: a
#: person confirming the system's verdict is the form the owner rejected on 2026-10-14). The journal
#: shows it, System Health counts it; a newer verdict on the same task and line supersedes it.
APPLICATION_HELD = "held"
#: Every spelling a stored held verdict may carry: until KR-32 the state was written ``proposed``,
#: and an installation keeps those rows until the applier judges them again. Readers ask for these.
HELD_SPELLINGS = (APPLICATION_HELD, "proposed")
#: The entry was edited after the reviewer read it (R-KR-23): the sweep raises a review of the new
#: text, and this verdict is not applied.
APPLICATION_STALE = "stale"
#: A newer verdict on the same entry and line counts, or the position changed after this one was
#: read.
APPLICATION_SUPERSEDED = "superseded"
#: It cannot be applied as given — the cause says why.
APPLICATION_REFUSED = "refused"
#: Applied, and the position read back is not what was written (R-KR-24): an alarm.
APPLICATION_MISMATCHED = "mismatched"
#: A person undid what it applied; it is not applied again on its own.
APPLICATION_UNDONE = "undone"

REASON_CODE_CHANGED = "code_changed"
REASON_BORROWED = "borrowed_code_differs"
#: A newer entry resembles another entry of its line — a PAIR task (KC-2.19; raised by KC-2.20).
REASON_SIMILAR_ENTRY = "similar_entry"
#: "Edited since its position was checked" — retired with the open review (KC-2.19, R-KR-01): an edit
#: is not a reason to check an entry against code. No sweep raises it any more.
REASON_ENTRY_CHANGED = "entry_changed"
#: "Never checked on this line" — the reason a probe of a known-answer set carries (R-KR-20).
#:
#: The retired "saved and never checked" detection raised REQUESTS under the same word (KC-D7). No
#: sweep raises a request for it any more, so a request carrying it alone was left by that detection,
#: and the sweep and the queue close it with its cause (`RETIRED_REASONS`). Probes keep it as their
#: live reason and are not closed by it (`claim_review_queue._retired`). A pass that raises requests
#: for never-checked entries again (the old base, KC-3.1) names a reason of its own.
REASON_NEVER_CHECKED = "unchecked"
RETIRED_REASONS = frozenset({REASON_NEVER_CHECKED, REASON_ENTRY_CHANGED})

#: Why a standing request was closed rather than reviewed — what a person reads on the request.
CAUSE_TICKET_HISTORY = (
    "the entry was distilled from a ticket — ticket history tells how the system developed, not how "
    "it is now, so it is not reviewed against the current code (R-KR-46)"
)
CAUSE_SAVE_IS_NOT_A_CHECK = (
    "raised only because the entry was saved or edited — neither is a reason to check an entry "
    "against code any more: the line may not hold the work yet (KC-D7, R-KR-01)"
)
#: Why a branch's request about a position it reads on other code is closed (R-KR-30, KC-2.20).
CAUSE_BORROWED_NOT_A_CHANGE = (
    "raised because a branch's code differs from the code this entry stands on elsewhere — but not by "
    "the branch's own change: no review checked the entry on any code, or the branch has not moved "
    "since the code a review checked it on was committed; a reader on that branch is told the entry "
    "was checked on other code (R-KR-30)"
)
#: Why a standing code task on a position of a kind the code does not check is closed (R-KR-58).
CAUSE_KIND_NOT_CODE_CHECKED = (
    "a decision or a measurement is not checked against code (KR-7); the position stands, and the "
    "reader is told the code under it moved"
)
#: Why a standing request about an entry review already set aside is closed (R-KR-49).
CAUSE_DISMISSED = (
    "review already marked this entry outdated or replaced on this line, and its text has not "
    "changed since — it is not reviewed again until it does (R-KR-49)"
)
#: Why a standing code task about a position whose code is again the code its verdict was checked on
#: is closed (KR-14): it asks whether the verdict holds on moved code, and nothing moved.
CAUSE_CODE_AS_CHECKED = (
    "the code this task was raised for is the code the entry's verdict was checked on again — the check "
    "was completed from the files git says did not change, or the code returned to it; the verdict "
    "stands, and the model is not asked a question already answered (KR-14)"
)
#: Why a standing task on a line nobody works on is closed (KR-16, KR-19, KR-20). ``{days}`` is the
#: activity window — the overlay refresh's (`branches.worked_on`); the panel finds these closures by their
#: opening words, which therefore stay as they were. The one statement that closes them does not know which
#: ground held for a line, so it names every one rather than inventing one.
CAUSE_LINE_INACTIVE = (
    "nobody works on this line — no commit inside the {days}-day activity window, or none since the tip "
    "it was first recorded at, and nobody asked about it or read on it inside that window, or it is no "
    "live line at all; its positions are kept and are checked again when work on the line resumes "
    "(KR-16, KR-19, KR-20)"
)
CAUSE_LINE_INACTIVE_OPENS = CAUSE_LINE_INACTIVE.split("{days}", 1)[0]
#: A divergence found on code older than the entry (it may describe work not committed then), and
#: the line now stands on code at least as new as the entry: the verdict is asked again there.
REASON_CODE_CAUGHT_UP = "code_caught_up"
#: An entry written over work its writer had not committed, and seven days later that work has not
#: reached its line (R-KR-54): the reviewer is asked whether it holds at the line's code.
REASON_WORK_NOT_LANDED = "work_not_landed"
#: A live entry of a base line that no review has given a verdict on that line, at a commit of the
#: line no older than the entry's last edit (KC-3.1, R-KR-07): the old base, checked against the code
#: as it is — a code task with no diff. Also the subject of its key: one request per text.
REASON_OLD_BASE = "old_base"
#: An entry of a base line whose only verdicts came from a change check — a diff task over a position
#: nobody had checked whole (KC-2.35). Given a diff, the reviewer answers whether the change broke the
#: entry, not whether it holds (KC-2.34: 0 of 11 entries wrong from birth found with a diff, 11 of 11
#: without), so «verified on code» there was never a check of the entry. It is asked whole once per
#: text, as the old base is; the lease gives it the old base's form (`claim_review_queue.asks_whole`).
REASON_CHANGE_CHECKED_ONLY = "change_checked_only"
#: The base's backlog: entries asked whole because no review read them whole yet — ordered by how often
#: agents are handed them, after every change (R-KR-07), at most `OLD_BASE_ENTRIES_PER_PASS` a pass.
BACKLOG_REASONS = (REASON_OLD_BASE, REASON_CHANGE_CHECKED_ONLY)
#: New old-base requests one pass raises for one project, the most delivered first: an old base ten
#: times the largest measured base (30 220 entries) is queued over thirteen hourly passes.
OLD_BASE_ENTRIES_PER_PASS = 2_500
#: Why a pass raised no old-base request and rewrote no weight: the reading the queue is ordered by
#: (R-KR-07, KR-9) could not be had.
OLD_BASE_UNORDERED = (
    "the project's delivery counts could not be read, and the old base is queued most delivered first "
    "(R-KR-07) — the next pass raises it; the requests this pass raised carry no weight and the standing "
    "ones keep theirs until a pass reads them (KR-9)"
)

#: How long an entry stays quiet before a request for it is taken (R-KR-01). A series of edits
#: within it is one review of the last of them.
DEFAULT_QUIET_WINDOW = timedelta(minutes=10)

#: How long a CODE task waits after the commit that raised it (KR-6). The same idea as the edit
#: window, pointed at the other side of the comparison: a series of commits is one review of the
#: last of them, because a new commit replaces the standing request (`RAISE_CYPHER`) and the wait
#: starts again from it. Six hours, measured on stable 2026-10-20: commits come in working-day
#: groups, and the answer's own p50 is 7,6 h — six hours glues a group into one review and does not
#: push the answer past where it already lands. A day was rejected: the answer is wanted the same
#: evening. 0 switches the wait off and is today's behaviour, so there is no flag beside the number.
DEFAULT_CODE_QUIET_WINDOW = timedelta(hours=6)

#: Rows per statement of one raise — ADR-190's bound on what one statement packs on the event loop.
RAISE_STATEMENT_ROWS = 500

#: Entries detection 0 reads per statement — each with its whole text, for the names in it (mean
#: 5 577 characters, the largest 410 194: `tests/scale_profile.py`).
BASELINE_PAGE_ENTRIES = 200
#: Entries detection 0 takes in one pass of one project: the old base of a project ten times the
#: largest measured (30 220 entries) is taken over thirteen hourly passes rather than in one statement
#: storm that would hold the sweep past its budget.
BASELINE_ENTRIES_PER_PASS = 2_500
#: Entry types that are history, not a description of the code: never measured against a later move,
#: and never compared with their neighbours — a changelog records what a task did on a date.
HISTORY_TYPES = frozenset({"changelog"})

#: Neighbours a new or edited entry is compared with on its line (KC-2.20, R-KR-01): the closest the
#: line can see. Measured on the declared supersessions of the largest base (2026-10-07,
#: `knowledge/note/8075a89a09e54fa6bd73ca871958e761` §6): with three the replaced entry
#: is among the neighbours for a minority of them — a limit of the index, named in the ADR.
PAIR_NEIGHBOURS = 3
#: (entry, line) pairs one listing hands out: the vector searches one pass makes for one project.
PAIR_ENTRIES_PER_LISTING = 300
#: Entries the first comparing pass marks compared per statement while it marks the old base.
PAIR_INIT_PAGE = 2_000
PAIR_SCANNED = "PAIR_SCANNED"

_DIGEST_DIGITS = 32

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RequestSpec:
    """One state the sweep found a position — or the lack of one — out of step with.

    ``task`` is what the reviewer will be asked (KC-2.19): a code task carries ``code_signature``,
    the code it is about; a pair task carries the other entry and that entry's content_hash.
    """

    entry_fqn: str
    line_fqn: str
    incarnation: str
    entry_hash: str
    code_signature: str
    reasons: tuple[str, ...]
    not_before: str
    #: When the change this request is about happened, as far as Council knows (KC-2.9): the
    #: entry's edit for a pair; for a move of code, the commit the line now stands on (KR-6 — until
    #: then this was "" and the request was timed from when the sweep noticed it, up to one sweep
    #: period late). "" when the line cannot say: an overlay older than its tip carries no commit
    #: time of its own. Not part of the key: the same state is the same request whenever seen.
    event_at: str = ""
    task: str = KNOWLEDGE_REVIEW_TASK_CODE
    other_entry_fqn: str = ""
    other_entry_hash: str = ""
    #: How often the hook showed agents the entry whole or quoted lately (KR-9) — the queue takes the
    #: weighed requests first, of every reason. Set from the pass's `Reading` (`_weighed`) and rewritten
    #: on every standing request each pass (`_reorder_delivered`); None — no reading was had, and no
    #: weight is written. Not part of the key.
    delivered: int | None = None
    pair_delivered: int | None = None
    #: KR-12, none of it part of the key. ``carry_candidate`` — the shift `claim_carry.carry_candidate`
    #: admits on a code change alone (`_own_request`), held in memory by the pass; ``carry_sha`` — the
    #: commit the carry would move the verdict to; ``carry_prev_holds`` — whether the verdict it would
    #: carry said the entry holds. ``carry`` — what `_carried` decided: a candidate, a holdout, or ""
    #: (not offered, or carrying is paused). Written with the request only when ``carry`` is set.
    carry: str = ""
    carry_sha: str = ""
    carry_prev_holds: bool | None = None
    carry_candidate: CarryCandidate | None = None

    @property
    def key(self) -> str:
        subject = (
            f"pair:{self.other_entry_fqn}@{self.other_entry_hash}"
            if self.task == KNOWLEDGE_REVIEW_TASK_PAIR else self.code_signature
        )
        return f"{self.entry_fqn}|{self.line_fqn}#{self.incarnation}|{self.entry_hash}|{subject}"


@dataclass(frozen=True)
class Reading:
    """What the hook showed agents whole or quoted lately (KR-9): a weight per entry, keyed as
    telemetry keeps it (`safe_identifier(entry_fqn)`), and the days those weights cover. Absent — a
    pass that could not read them — is ``None`` wherever a reading is taken, never an empty one: an
    empty reading says nobody was shown anything."""

    weights: Mapping[str, int]
    window_days: int = 0

    def of(self, entry_fqn: str) -> int:
        """The entry's weight; 0 for one the reading does not hold."""
        return int(self.weights.get(safe_identifier(entry_fqn), 0))


def request_fqn(project_id: str, spec: RequestSpec) -> str:
    """The one address of a state: the same state found twice is the same request."""
    return f"{project_id}::claim-review/{_digest(spec.key)}"


def line_checkout(line: Mapping[str, Any]) -> tuple[str, str]:
    """The commit a review of ``line`` checks out, and when it was made ("" — unknown).

    The overlay's commit on a line that has one, else the line's tip — the code the graph's
    fingerprints describe. The one rule for the lease, the applier — which keeps a verdict's
    fingerprints only while the line still stands on the commit checked — and this sweep.
    """
    overlay_sha = str(line.get("overlay_sha") or "")
    use_overlay = described_commit.reads_overlay(line)
    tip_sha = str(line.get("tip_sha") or "")
    # The line's record knows when its TIP was committed, not when an older overlay commit was.
    committed_at = (
        str(line.get("tip_committed_at") or "")
        if not use_overlay or overlay_sha == tip_sha else ""
    )
    return (overlay_sha if use_overlay else tip_sha), committed_at


def code_caught_up(claim: StoredClaim, checkout: str, committed_at: str) -> bool:
    """A divergence found on code older than the entry, and the line now on newer code that is at
    least as new as the entry — the divergence is a fact about that older commit and says nothing
    about the work the entry describes, so it is asked again here (ADR-195, KC-2.7).

    False when either order is unknown: nothing here can say the line caught up.
    """
    return (
        bool(claim.diverges_since)
        and code_predates_claim(claim.code_committed_at, claim.written_at) is True
        and bool(checkout) and checkout != claim.check.commit
        and code_predates_claim(committed_at, claim.written_at) is False
    )


def code_signature(identities: Iterable[str], fingerprints: Mapping[str, str | None]) -> str:
    """The code a position's identities have in ``fingerprints`` — three states spelled apart from each
    other and from every fingerprint (KR-14): a symbol that is gone (``-``), one there but unmeasured
    (``?``, None), and one whose code was never read at all (``!``, `UNKNOWN_FINGERPRINT` — the line
    left the commit checked before the verdict was recorded). Glued, a check that could not compare
    reads as the same state as unmeasured code, and the change is never raised. Empty when the
    position names no code."""
    parts = [f"{identity}={_spelled(fingerprints, identity)}" for identity in sorted(set(identities))]
    return _digest("\n".join(parts)) if parts else ""


def _spelled(fingerprints: Mapping[str, str | None], identity: str) -> str:
    if identity not in fingerprints:
        return "-"
    value = fingerprints[identity]
    return "?" if value is None else "!" if value == UNKNOWN_FINGERPRINT else value


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_DIGEST_DIGITS]


@dataclass(frozen=True)
class Serving:
    """What one pass serves (KC-2.18, KR-16): nothing while the project's knowledge review is switched
    off (``paused``); otherwise the lines somebody works on (`branches.worked_on`) — a line still at the
    tip it was first recorded at (KR-19), or whose last commit is older than ``active_days`` (0: no
    window), and that nobody asked about or read on inside that window (KR-20), keeps its positions and
    gets no task. The window is the overlay refresh's (`settings.branch_overlay_active_days`): one answer
    to «does anybody work on this line» for both readers."""

    paused: bool = False
    active_days: int = 0


#: A pass with no activity window, the review switched on — what a caller that names nothing gets. No line
#: is judged by its age; one nobody asked about that is still at the tip it was first recorded at is still not
#: served (KR-19: that is no age). The service names the window it ships (`settings.branch_overlay_active_days`).
NO_ACTIVITY_WINDOW = Serving()


def lines_worked_on(
    lines: Mapping[str, Mapping[str, Any]], *, active_days: int, now: str,
) -> dict[str, Mapping[str, Any]]:
    """The lines a pass serves (KR-16): the overlay refresh's own rule, never a copy of it."""
    return {fqn: line for fqn, line in lines.items() if branches.worked_on(line, active_days=active_days, now=now)}


@dataclass
class SweepReport:
    """What one sweep found and did. ``found`` counts states by reason before deduplication;
    ``raised`` is the requests it wrote new, ``already`` the states it found already requested."""

    enabled_at: str = ""
    lines: int = 0
    found: dict[str, int] = field(default_factory=dict)
    raised: int = 0
    already: int = 0
    obsoleted: int = 0
    #: Pending requests the review no longer takes, closed with their cause (`CAUSE_*`): ticket
    #: history, a retired detection, an entry set aside, a kind the code does not check, a borrowed
    #: shift that is no change, and a code task whose code is again the code checked (KR-14).
    closed: int = 0
    #: The project's knowledge review is switched off (KC-2.18): nothing was raised or closed.
    paused: bool = False
    #: Positions written for the code an entry was written on (detection 0), and positions with no
    #: verdict whose code was taken again for an edited text or a line whose code became known.
    baselined: int = 0
    baselines_retaken: int = 0
    #: (entry, line) pairs of the old base marked compared without a comparison: written once, by the
    #: first pass that compares (KC-2.20); afterwards only what is written, edited or merged is asked.
    pairs_initialised: int = 0
    #: Entries written over uncommitted work whose work reached their line in this pass (R-KR-55).
    work_landed: int = 0
    #: The old base (KC-3.1): entries found and left for later passes by `OLD_BASE_ENTRIES_PER_PASS`;
    #: entries whose line's code is older than their last edit, or of an unknown order, waiting for
    #: newer code; and why no old-base request was raised at all ("" — the step ran).
    old_base_left: int = 0
    old_base_waiting: int = 0
    old_base_skipped: str = ""
    #: Pending pair tasks asked about the older of their two entries, raised again about the newer
    #: (`_reoriented_pairs`): those raised before the rule, and any whose times moved since.
    pairs_reoriented: int = 0
    #: Positions the detections passed over because the code does not check their kind (R-KR-58).
    #: It counts POSITIONS READ, not requests avoided: the rule is applied before the signature that
    #: would say whether a request was due, so a decision whose code never moved is counted too. The
    #: number a pass avoids calling the model with is `found`, which no longer carries them.
    kind_exempt: int = 0
    #: KR-12: shifts offered to the carry this pass, and those sent to the model as holdouts instead.
    carry_candidates: int = 0
    carry_holdouts: int = 0
    #: The project's agreement the pass marked by — its last answered holdouts and how many agreed —
    #: and whether that paused carrying (`claim_carry.carry_paused`): nothing was offered then.
    carry_paused: bool = False
    carry_answered: int = 0
    carry_agreed: int = 0
    #: KR-17: borrowed positions whose fingerprints differ from a line standing on the very commit they
    #: were checked on — two lines on one commit hold one code, so nothing was raised.
    borrowed_same_commit: int = 0
    #: KR-16: of ``lines``, those nobody works on (`branches.worked_on`) — no detection raised anything
    #: on them — and the tasks standing on them that the pass closed with `CAUSE_LINE_INACTIVE`. Not in
    #: ``closed``, which counts what review no longer takes at all.
    lines_inactive: int = 0
    closed_line_inactive: int = 0

    def count(self, reasons: Iterable[str]) -> None:
        for reason in reasons:
            self.found[reason] = self.found.get(reason, 0) + 1


def ticket_history(alias: str) -> str:
    """Cypher: the entry bound to ``alias`` was distilled from a ticket (R-KR-46).

    Its provenance says so — stamped when the ticket-distill job creates it, from the job's token
    (`agent_job_contract.provenance_source_for_job`), and healed by the ticket reconciliation for
    entries written before that (`ticket_links`). Never a tag the model wrote.
    """
    return f"coalesce({alias}.{PROVENANCE_SOURCE}, '') = '{SOURCE_DISTILL}'"


def reviewable(alias: str, *, held: bool = False) -> str:
    """Cypher: the entry bound to ``alias`` is one knowledge review covers — the one rule.

    The entries delivery shows (`drafts`, with no reader: a draft is nobody's to review until it is
    published) that are not ticket history. The sweep raises only for these, and the queue hands the
    reviewer only these (`claim_review_queue`).

    ``held`` also admits a held entry (`held`, HK-D25): its line is not established, and the review is what
    establishes it — only on the roads that resolve a hold: the old base of a base line, the lease, the
    applier. No other detection takes one: a held entry has no position to measure a move from, and a pair
    verdict from it would mark trusted knowledge with a claim nobody placed on a line.
    """
    return f"(({delivery_visibility_filter(alias, admit_held=held)}) AND NOT {ticket_history(alias)})"


#: Why a probe of a known-answer set drawn before KC-2.19 is closed rather than answered.
CAUSE_OPEN_FORM_PROBE = (
    "a probe of the withdrawn open review — one entry asked whether everything it says is true; the "
    "reviewer is given tasks now (KC-2.19), and a set of pairs measures it"
)


def open_form_probe(alias: str) -> str:
    """Cypher: the node bound to ``alias`` is a known-answer probe drawn before KC-2.19 — it has a
    probe's kind and no task. A request has no kind, so this never holds for one."""
    return f"({alias}.kind IS NOT NULL AND {alias}.task IS NULL)"


def retired_only(alias: str) -> str:
    """Cypher: the request bound to ``alias`` was raised for nothing but retired reasons."""
    reasons = f"coalesce({alias}.reasons, [])"
    return f"(size({reasons}) > 0 AND all(why IN {reasons} WHERE why IN $retired))"


#: An instant as the graph stores it — UTC, whole seconds, ``Z``. Only these are compared by a
#: statement: lexical order is time order for them, and anything else stays "unknown".
_STORED_INSTANT = r"\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z"


def borrowed_asks_review(
    claim: StoredClaim, line: Mapping[str, Any], merged_here: Collection[str],
) -> bool:
    """Whether a position ``line`` reads from another line asks a review on ``line`` when their code
    differs (R-KR-30) — only when the difference can be this line's own change.

    - A position on a line merged into this one: this line holds that code, so a difference is its
      own change since — the entry's code moved (R-KR-02).
    - A position no review checked on code (`checked_on_code`): it records only the code the entry
      was written on. A line that differs is told so by its label; a review per such line would be
      «saved and never checked» once per branch (10 710 requests on the stand, 2026-10-07).
    - A checked position, read by a line whose code is older than the code it was checked on
      (`line_checkout` against ``code_committed_at``): the line lags; it is asked once it moves past
      that code. An unknown order is not a lag.

    `borrowed_not_a_change` is the same rule for a statement, coarser and never wider.
    """
    if claim.line_fqn in merged_here:
        return True
    if not checked_on_code(claim):
        return False
    _, committed_at = line_checkout(line)
    return code_predates_claim(committed_at, claim.code_committed_at) is not True


def borrowed_not_a_change(request: str, entry: str, line: str) -> str:
    """Cypher: the request bound to ``request`` was raised only because the line bound to ``line``
    reads the entry bound to ``entry`` on other code, and `borrowed_asks_review` would not ask it now —
    no position of the entry stands on a line merged into this one, and none was checked on code this
    line has moved past. It closes what was raised before the rule (10 710 on the stand, 2026-10-07).

    Coarser than `borrowed_asks_review`, never wider: any checked position of the entry on any line
    counts, the line's time is its tip's and only when its overlay (if any) stands on that tip, and an
    instant not stored as `_STORED_INSTANT` is unknown — each keeps the request.
    """
    reasons = f"coalesce({request}.reasons, [])"
    tip_known = (
        f"(coalesce({line}.tip_committed_at, '') =~ '{_STORED_INSTANT}' "
        f"AND (coalesce({line}.overlay_sha, '') IN ['', coalesce({line}.tip_sha, '')] "
        f"OR toLower(toString(coalesce({line}.is_base, ''))) = 'true'))"
    )
    return (
        f"(size({reasons}) > 0 AND all(why IN {reasons} WHERE why = '{REASON_BORROWED}') "
        f"AND {line} IS NOT NULL "
        f"AND NOT EXISTS {{ MATCH ({entry})-[:HAS_CLAIM]->(:KnowledgeClaim)-[:CLAIMED_ON]->(:Branch)"
        f"-[:MERGED_INTO]->({line}) }} "
        f"AND NOT EXISTS {{ MATCH ({entry})-[:HAS_CLAIM]->(v:KnowledgeClaim) "
        f"WHERE coalesce(v.kind, '') <> '' AND coalesce(v.archived_at, '') = '' "
        f"AND NOT ({tip_known} AND coalesce(v.code_committed_at, '') =~ '{_STORED_INSTANT}' "
        f"AND {line}.tip_committed_at < v.code_committed_at) }})"
    )


def kind_not_code_checked(request: str, entry: str, line: str) -> str:
    """Cypher: ``request`` is a code task about a position of a kind the code does not check
    (R-KR-58) — the statement form of `claims.code_checks_kind`, reading the same set so the sweep
    and this closing cannot answer differently.

    Two shapes, because a code task is not always about a position on its own line:

    - the entry holds such a position ON the request's line — detections 1, `work_not_landed` and
      the backlog asked whole;
    - the entry holds NO position the code checks anywhere, and holds one of an exempt kind — the
      BORROWED request (detection 2), which is about the position its line READS from another line.
      Coarser than `_borrowed`, never wider, for the reason `borrowed_not_a_change` is: reproducing
      a reader's hops in a statement costs the branch graph, and any position with a kind the code
      checks (``""`` included) keeps the request. Found by the live smoke on 2026-10-20: a borrowed
      request raised before its position became a decision was closed by neither half.
    """
    kinds = ", ".join(f"'{kind}'" for kind in sorted(KINDS_NOT_CHECKED_BY_CODE))
    live = "coalesce(c_k.archived_at, '') = ''"
    on_this_line = (
        f"EXISTS {{ MATCH ({entry})-[:HAS_CLAIM]->(c_k:KnowledgeClaim)-[on_k:CLAIMED_ON]->({line}) "
        f"WHERE coalesce(on_k.incarnation, '1') = coalesce({line}.incarnation, '1') "
        f"AND {live} AND c_k.kind IN [{kinds}] }}"
    )
    nowhere_code_checked = (
        f"NOT EXISTS {{ MATCH ({entry})-[:HAS_CLAIM]->(c_k:KnowledgeClaim) "
        f"WHERE {live} AND NOT coalesce(c_k.kind, '') IN [{kinds}] }} "
        f"AND EXISTS {{ MATCH ({entry})-[:HAS_CLAIM]->(c_k:KnowledgeClaim) "
        f"WHERE {live} AND c_k.kind IN [{kinds}] }}"
    )
    return (
        f"coalesce({request}.task, '{KNOWLEDGE_REVIEW_TASK_CODE}') = '{KNOWLEDGE_REVIEW_TASK_CODE}' "
        f"AND (({on_this_line}) OR ({nowhere_code_checked}))"
    )


def dismissed_on_line(entry: str, line: str) -> str:
    """Cypher: the entry bound to ``entry`` was set aside on the line bound to ``line`` and its text
    has not changed since (R-KR-49) — `dismissed`, as a statement can ask it.

    Read from the entry's own position on that line: marked outdated, or replaced by a live
    position on the same line. A replacement read from another line is the sweep's to judge, with
    the line's reach (`replaced_on`).

    The replacement is found FROM the position (KR-25): its replacing positions are the few that
    enter it by ``SUPERSEDES``, and whether one stands on ``line`` is asked of that one, with both
    ends bound. Written as one pattern through the line, the planner was free to walk it from the
    line — and inside the subquery it does not know the line is a line, so it estimates that walk as
    the store's ``CLAIMED_ON`` edges over every node of the store: a fraction of a row on an
    installation, every position of the line in fact. On the stand (2026-10-29, 7.2 million nodes,
    2 503 positions on ai_council's `stable`) the close-out read 116 016 843 times for 2 354 pending
    requests and the queue's due read 2 205 691 times for 50; from the position, 150 613 and 33 305.
    """
    return (
        f"EXISTS {{ MATCH ({entry})-[:HAS_CLAIM]->(dc:KnowledgeClaim)-[don:CLAIMED_ON]->({line}) "
        f"WHERE coalesce(don.incarnation, '1') = coalesce({line}.incarnation, '1') "
        f"AND dc.entry_hash = {entry}.content_hash "
        f"AND (toLower(toString(coalesce(dc.outdated, ''))) = 'true' "
        f"OR EXISTS {{ MATCH (dc)<-[:SUPERSEDES]-(ds:KnowledgeClaim) "
        f"WHERE coalesce(ds.archived_at, '') = '' "
        f"AND EXISTS {{ (ds)-[dson:CLAIMED_ON]->({line}) "
        f"WHERE coalesce(dson.incarnation, '1') = coalesce({line}.incarnation, '1') }} }}) }}"
    )


def read_whole(alias: str) -> str:
    """Cypher: the entry bound to ``alias`` is no longer than one review reads (`ENTRY_MAX_CHARS`, KR-49).

    WHAT IT DOES NOT DO: read the body — it reads the length its writers store beside it (`content_chars`).
    An entry with no stored length (written before KR-49, until graph-service's start completes it) reads as
    short, as every entry did before; the orchestrator still closes one too long when it is taken, and so it
    does an entry that grew between the raise and the take. It is not in `reviewable`: the queue leases what
    stands by that rule, and a request standing for a long entry is the orchestrator's to close.
    """
    return f"coalesce({alias}.content_chars, 0) <= {ENTRY_MAX_CHARS}"


_REVIEWABLE = reviewable("k")
_READ_WHOLE = read_whole("k")
#: An entry review checks against CODE: reviewable, no longer than one review reads (KR-49), and not
#: waiting for work its writer had not committed yet (R-KR-54) — until that work is on its line, the
#: line's code is not what it describes. Pair tasks do not compare code: they take every reviewable entry
#: one review reads (`_PAIRED`).
_CODE_CHECKED = f"({_REVIEWABLE} AND {_READ_WHOLE} AND NOT {awaits_its_work('k')})"
#: The old base's rule: `_CODE_CHECKED`, a held entry admitted — the first check of a held entry on its base
#: line is what settles its hold (HK-D25, `claim_application.settle_hold`).
_FIRST_CHECKED = f"({reviewable('k', held=True)} AND {_READ_WHOLE} AND NOT {awaits_its_work('k')})"
_PAIRED = f"({_REVIEWABLE} AND {_READ_WHOLE})"

def review_state_fqn(project_id: str) -> str:
    """The project's one `KnowledgeReviewState` node: when review began, and since when it is
    switched off (KC-2.18)."""
    return f"{project_id}::knowledge-review-state"


STATE_CYPHER = """
// claim-reviews:state
MERGE (s:KnowledgeReviewState {fqn: $fqn, project_id: $pid})
ON CREATE SET s.enabled_at = $now
SET s:Entity
""" + base_entity_mark("s") + """
FOREACH (_ IN CASE WHEN $paused THEN [1] ELSE [] END | SET s.paused_at = coalesce(s.paused_at, $now))
FOREACH (_ IN CASE WHEN $paused THEN [] ELSE [1] END | REMOVE s.paused_at)
RETURN s.enabled_at AS enabled_at
"""

ACTIVE_LINES_CYPHER = """
// claim-reviews:active-lines
MATCH (b:Entity) WHERE b.project_id = $pid AND b:Branch AND b.status = $active
RETURN b.fqn AS fqn, b.repo_id AS repo_id, b.name AS name,
       coalesce(b.incarnation, '1') AS incarnation,
       coalesce(b.overlay_computed_at, '') <> '' AS has_overlay,
       coalesce(b.tip_sha, '') AS tip_sha, coalesce(b.overlay_sha, '') AS overlay_sha,
       coalesce(b.tip_committed_at, '') AS tip_committed_at,
       toLower(toString(coalesce(b.is_base, ''))) = 'true' AS is_base,
       b.status AS status, coalesce(b.observed, 'true') AS observed,
       coalesce(b.overlay_demanded_at, '') AS demanded_at, coalesce(b.merge_request, '') AS merge_request,
       coalesce(b.tip_first_recorded, '') AS tip_first_recorded,
       coalesce(b.reader_seen_at, '') AS reader_seen_at
"""

#: The lines a pass served, on the project's review state (KR-16): the pair listing that follows the
#: sweep reads them, and the panel counts them. A task standing on a line it did not serve is closed with
#: its cause — never one a person asked for (R-KR-53), never one a run holds (leased).
SERVED_LINES_CYPHER = """
// claim-reviews:served-lines
MATCH (s:KnowledgeReviewState {fqn: $fqn})
SET s.lines_worked_on = $served, s.lines_inactive = size($idle)
WITH s
OPTIONAL MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status = $pending AND r.line_fqn IN $idle AND r.requested_at IS NULL
SET r.status = $obsolete, r.waiting_for = null, r.cause = $cause, r.cause_at = $now, r.obsoleted_at = $now
RETURN count(r) AS closed
"""

#: How many entries of the project review would cover are longer than one review reads (KR-49) — written on its
#: review state by every pass that serves the project, 0 included: the pass raises nothing for them, and the health
#: read names them. Sought by `KnowledgeEntry(project_id, content_chars)`, so only the long ones are read and no
#: body is: a filter over the project's entries would read every entry on every pass. What review covers is counted
#: in a CASE, not filtered: as a filter, even past a WITH, the planner spread the rule's disjunctions into one seek
#: each on some statistics — three seeks of the same entries (the plan gate, 2026-11-16).
OVERSIZED_CYPHER = f"""
// claim-reviews:oversized
MATCH (k:KnowledgeEntry)
USING INDEX SEEK k:KnowledgeEntry(project_id, content_chars)
WHERE k.project_id = $pid AND k.content_chars > {ENTRY_MAX_CHARS}
WITH count(CASE WHEN {_REVIEWABLE} AND NOT coalesce(k.type, '') IN $history THEN 1 END) AS oversized
MATCH (s:KnowledgeReviewState {{fqn: $fqn}})
SET s.oversized_entries = oversized, s.oversized_at = $now
RETURN oversized
"""

OWN_POSITIONS_CYPHER = f"""
// claim-reviews:own-positions
MATCH (b:Branch) WHERE b.fqn IN $line_fqns
MATCH (k:KnowledgeEntry)-[:HAS_CLAIM]->(c:KnowledgeClaim)-[on:CLAIMED_ON]->(b)
WHERE coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1') AND {_CODE_CHECKED}
RETURN b.fqn AS line_fqn, k.fqn AS entry_fqn, k.content_hash AS content_hash,
       k.revision_seq IS NOT NULL AS revised, toString(k.updated_at) AS updated_at, properties(c) AS claim
"""

#: The lines a live position stands on that replaces each given one (R-KR-25): a position is replaced
#: for a reader only by a replacing position that reader reaches, so the caller judges these lines
#: against its line's reach.
#:
#: The seek is pinned (KR-22): planned on stale index statistics the statement scanned the whole index
#: for every position — 6.4 million store accesses at ten times the volume where the seek costs 15 000.
#: ``SEEK``, not a plain ``USING INDEX``, which a planner may honour by scanning the whole index (the
#: ADR-117 amendment of 2026-10-24). The index is the label's own (`Neo4jRepository._ensure_label_index`).
REPLACED_FROM_CYPHER = """
// claim-reviews:replaced-from
UNWIND $claim_fqns AS f
MATCH (c:KnowledgeClaim {fqn: f})<-[:SUPERSEDES]-(src:KnowledgeClaim)-[on:CLAIMED_ON]->(b:Branch)
USING INDEX SEEK c:KnowledgeClaim(fqn)
WHERE coalesce(src.archived_at, '') = '' AND coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1')
RETURN f AS fqn, collect(DISTINCT b.fqn) AS lines
"""

#: Lines a position on another line was merged into — the stored merge pairs are already the
#: closure of history (ADR-168), so one hop names every line merged in.
MERGED_IN_CYPHER = """
// claim-reviews:merged-in
MATCH (merged:Branch)-[:MERGED_INTO]->(target:Branch)
WHERE target.fqn IN $line_fqns AND EXISTS { MATCH (:KnowledgeClaim)-[:CLAIMED_ON]->(merged) }
RETURN target.fqn AS line_fqn, collect(DISTINCT merged.fqn) AS sources
"""

POSITIONS_ON_LINES_CYPHER = f"""
// claim-reviews:entries-on-lines
MATCH (k:KnowledgeEntry)-[:HAS_CLAIM]->(:KnowledgeClaim)-[:CLAIMED_ON]->(b:Branch)
WHERE b.fqn IN $line_fqns AND {_CODE_CHECKED}
RETURN DISTINCT k.fqn AS entry_fqn
"""

#: Entries anchored to code a branch's overlay holds: the overlay's functions and classes, and its
#: measured files (R-KR-56), by the identity they share with the base node an entry DOCUMENTS — and,
#: for a file, the entries bound to a whole part of the code holding it (R-KR-57: a directory, a
#: package, the file's module), whose position may be measured by it.
OVERLAY_ANCHORED_CYPHER = f"""
// claim-reviews:overlay-anchored
MATCH (o:Entity) WHERE o.project_id = $overlay
  AND (o:Function OR o:Class OR (o:File AND coalesce(o.content_fingerprint, o.file_fingerprint) IS NOT NULL))
  AND toLower(toString(coalesce(o.overlay_stub, ''))) <> 'true'
WITH substring(o.fqn, size($overlay) + 2) AS identity
MATCH (base:Entity {{fqn: $pid + '::' + identity}})
CALL (base) {{
    MATCH (base)<-[:DOCUMENTS]-(k:KnowledgeEntry) RETURN k
    UNION
    WITH base WHERE base:File
    {holders_of("base", "h")}
    MATCH (h)<-[:DOCUMENTS]-(k:KnowledgeEntry) RETURN k
}}
WITH DISTINCT k WHERE {_CODE_CHECKED}
RETURN k.fqn AS entry_fqn
"""

#: The kind of the position each (entry, line) pair holds — for a detection that reaches a code task
#: without a position in hand (R-KR-58). A pair holds at most one position by construction
#: (`claims.claim_fqn_for`), so a pair the answer does not name holds none.
POSITION_KINDS_CYPHER = """
// claim-reviews:position-kinds
UNWIND $pairs AS pair
MATCH (k:KnowledgeEntry {fqn: pair.entry})-[:HAS_CLAIM]->(c:KnowledgeClaim)-[on:CLAIMED_ON]->(b:Branch {fqn: pair.line})
WHERE coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1') AND coalesce(c.archived_at, '') = ''
RETURN pair.entry AS entry_fqn, pair.line AS line_fqn, coalesce(c.kind, '') AS kind
"""

#: The entries a borrowed position or a waiting work is about, by address, with the head's hash — the text of an
#: entry with no revision on any line. The rows it marks ``revised`` are read again on the line the task is raised on
#: (`claim_line_text.on_the_line_s_text`) before anything is compared (ADR-233, BR-4.4d-2b).
ENTRY_STATES_CYPHER = f"""
// claim-reviews:entry-states
MATCH (k:KnowledgeEntry) WHERE k.fqn IN $entry_fqns AND {_CODE_CHECKED}
RETURN k.fqn AS entry_fqn, k.content_hash AS content_hash, toString(k.updated_at) AS updated_at,
       k.revision_seq IS NOT NULL AS revised
"""

#: Detection 0's entries on one line, a page at a time: the line's own entries — anchored on it, or
#: on a branch merged into it where they hold no position (the borrowed detection reads those) — with
#: no position here, or a position with no verdict whose code is to be taken (again): its entry's
#: text changed, it was written by a pair task and holds no code yet, it documents a measured file
#: (R-KR-56) it has not taken — a file measured after the position was written — or it holds no
#: code and is bound to a whole part of the code (R-KR-57) it has not walked. A file and a binding
#: are taken once: one the line cannot measure (an overlay written before the stamp, a directory of
#: images) is not asked for every pass.
BASELINE_SCOPE_CYPHER = f"""
// claim-reviews:baseline-scope
MATCH (b:Branch {{fqn: $line_fqn}})
{line_scope("b", revisions=True)}
WITH b, k, home WHERE k.fqn > $after AND NOT coalesce(k.type, '') IN $history AND {_CODE_CHECKED}
OPTIONAL MATCH (k)-[:HAS_CLAIM]->(c:KnowledgeClaim)-[on:CLAIMED_ON]->(b)
WHERE coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1')
WITH DISTINCT k, b, c, home
// The text the line reads (the parameters of `claim_line_text.line_text_scope` for this line) — null for an
// entry with no revision, whose text is its head's; an entry the line deleted takes no position here.
CALL (k) {{ WITH k, {REVISED_TEXT} AS line_text RETURN line_text }}
WITH k, b, c, home, line_text
// A merged-in entry's own position would stand on the branch it is anchored on: asked of that one
// branch, from the entry — never of every branch merged into the line, for every entry.
WHERE NOT coalesce(line_text.tombstone, false) AND ((c IS NULL AND (home = b OR NOT EXISTS {{
        MATCH (k)-[:HAS_CLAIM]->(:KnowledgeClaim)-[hon:CLAIMED_ON]->(home)
        WHERE coalesce(hon.incarnation, '1') = coalesce(home.incarnation, '1') }}))
   OR (c IS NOT NULL AND coalesce(c.kind, '') = '' AND coalesce(c.archived_at, '') = ''
       AND ((coalesce(c.review_run, '') = '' AND c.entry_hash <> coalesce(line_text.content_hash, k.content_hash))
            OR coalesce(c.verified_commit, '') = ''
            OR EXISTS {{ MATCH (k)-[:DOCUMENTS]->(f:File)
                        WHERE f.content_fingerprint IS NOT NULL
                          AND NOT f.fqn IN coalesce(c.baseline_files, []) }}
            OR (coalesce(c.verified_fingerprints, '{{}}') = '{{}}'
                AND EXISTS {{ MATCH (k)-[:DOCUMENTS]->(w) WHERE {whole_part_bound("w")}
                             AND NOT w.fqn IN coalesce(c.baseline_wide, []) }}))))
WITH k, c, line_text ORDER BY k.fqn
WITH k, line_text, head(collect(c)) AS c
RETURN k.fqn AS entry_fqn, coalesce(line_text.content_hash, k.content_hash) AS content_hash,
       coalesce(line_text.title, k.title, '') + '\n' + coalesce(line_text.content, k.content, '') AS text,
       [(k)-[:DOCUMENTS]->(d) WHERE d:Function OR d:Class | d.fqn] AS anchors,
       [(k)-[:DOCUMENTS]->(f:File) WHERE f.content_fingerprint IS NOT NULL | f.fqn] AS files,
       [(k)-[:DOCUMENTS]->(w) WHERE {whole_part_bound("w")} | w.fqn] AS wide,
       CASE WHEN c IS NULL THEN NULL ELSE properties(c) END AS claim
ORDER BY entry_fqn LIMIT $page
"""

#: The old base of one base line (KC-3.1, R-KR-07): its own entries review checks against code — a held
#: one among them (HK-D25: the review settles its hold) — not history, with no verdict on the line — nor, for an
#: entry merged in, on the branch it is anchored on
#: — not set aside there by review (R-KR-49: a pair task's «replaced» is a verdict too, with no kind),
#: and not asked already: no old-base request ever raised for this text on this incarnation, and no
#: code task standing for it. Whether the line's code is as new as the entry is the caller's to judge.
#: The text is the line's (ADR-233, BR-4.4d-2b), chosen as detection 0 chooses it: an entry a branch merged in
#: edited is the line's own, it is asked about the text the line reads, and one the line reads as deleted is not.
OLD_BASE_SCOPE_CYPHER = f"""
// claim-reviews:old-base-scope
MATCH (b:Branch {{fqn: $line_fqn}})
{line_scope("b", revisions=True)}
WITH b, k, home WHERE NOT coalesce(k.type, '') IN $history AND {_FIRST_CHECKED}
  AND NOT {dismissed_on_line("k", "b")}
WITH b, k, collect(DISTINCT home) AS homes
// The line's text (`claim_line_text.line_text_scope`'s parameters): null for an entry with no revision.
CALL (k) {{ WITH k, {REVISED_TEXT} AS line_text RETURN line_text }}
WITH b, k, homes, coalesce(line_text.content_hash, k.content_hash) AS entry_hash
  WHERE NOT coalesce(line_text.tombstone, false)
CALL (b, k, homes) {{
    OPTIONAL MATCH (k)-[:HAS_CLAIM]->(c:KnowledgeClaim)-[on:CLAIMED_ON]->(l:Branch)
    WHERE (l = b OR l IN homes) AND coalesce(on.incarnation, '1') = coalesce(l.incarnation, '1')
      AND coalesce(c.kind, '') <> '' AND coalesce(c.archived_at, '') = ''
    RETURN count(c) AS verdicts,
           count(CASE WHEN toLower(toString(c.checked_whole)) = 'true' THEN 1 END) AS whole,
           collect(DISTINCT coalesce(c.kind, '')) AS kinds
}}
// No code verdict: the old base. Verdicts, none of them a whole check: asked whole once (KC-2.35).
WITH b, k, kinds, entry_hash,
     CASE WHEN verdicts = 0 THEN $old_base WHEN whole = 0 THEN $change_checked_only END AS reason
WHERE reason IS NOT NULL
  AND NOT EXISTS {{
    MATCH (r:ClaimReviewRequest)
    WHERE r.project_id = $pid AND r.entry_fqn = k.fqn AND r.line_fqn = b.fqn
      AND r.entry_hash = entry_hash AND coalesce(r.incarnation, '1') = coalesce(b.incarnation, '1')
      AND (reason IN coalesce(r.reasons, [])
           OR (r.status IN [$pending, $leased] AND coalesce(r.task, $code) = $code)) }}
RETURN k.fqn AS entry_fqn, entry_hash AS content_hash, toString(k.updated_at) AS updated_at,
       reason, kinds
"""

#: Every request still waiting or in a run's hands, with the weight it is ordered by (KR-9). A request
#: that never carried one reads 0, as the queue's order reads it: a pass writes only what moved.
STANDING_WEIGHTS_CYPHER = """
// claim-reviews:standing-weights
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status IN [$pending, $leased]
RETURN r.fqn AS fqn, r.entry_fqn AS entry_fqn, coalesce(r.delivered, 0) AS delivered,
       r.other_entry_fqn AS other_entry_fqn, coalesce(r.pair_delivered, 0) AS pair_delivered
"""

#: The days the weights cover, kept on the project's review state for the queue's page (KR-9).
SET_DELIVERY_WINDOW_CYPHER = """
// claim-reviews:set-delivery-window
MATCH (s:KnowledgeReviewState {fqn: $fqn})
SET s.delivery_window_days = $days
"""

SET_DELIVERED_CYPHER = """
// claim-reviews:set-delivered
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
SET r.delivered = row.delivered, r.pair_delivered = row.pair_delivered
RETURN count(r) AS set
"""

#: The first comparing pass marks one line's old base compared, a page at a time — each entry at the text the line
#: reads (`claim_line_text.line_text_scope`'s parameters; the head for an entry with no revision).
INIT_PAIR_SCANS_CYPHER = f"""
// claim-reviews:pair-scans-init
MATCH (b:Branch {{fqn: $line_fqn}})
{line_scope("b", revisions=True)}
WITH b, k WHERE k.fqn > $after AND NOT coalesce(k.type, '') IN $history AND {_REVIEWABLE}
WITH DISTINCT k, b ORDER BY k.fqn LIMIT $page
CALL (k) {{ WITH k, {REVISED_TEXT} AS line_text RETURN line_text }}
MERGE (k)-[s:{PAIR_SCANNED}]->(b)
SET s.entry_hash = coalesce(line_text.content_hash, k.content_hash), s.incarnation = coalesce(b.incarnation, '1'),
    s.scanned_at = $now, s.silent = true
RETURN count(s) AS marked, max(k.fqn) AS last
"""

PAIRS_SINCE_CYPHER = """
// claim-reviews:pairs-since
MATCH (s:KnowledgeReviewState {fqn: $fqn})
RETURN coalesce(s.pairs_since, '') AS pairs_since, s.lines_worked_on AS served
"""

SET_PAIRS_SINCE_CYPHER = """
// claim-reviews:set-pairs-since
MATCH (s:KnowledgeReviewState {fqn: $fqn})
SET s.pairs_since = coalesce(s.pairs_since, $now)
RETURN s.pairs_since AS pairs_since
"""

#: A project's pending pair tasks still about their entry's current text, with both entries' edit
#: times — which side each should ask about is `PairSpec.newer_first`'s to say, not this query's. Turning one
#: is a raise, so neither entry may be longer than one review reads (KR-49): such a pair stands as it was.
#: The texts are the heads'; a row with a ``revised`` entry is read again on its request's line, and its entry's
#: text compared there, before anything is turned (`_pending_pairs_on_their_lines`, ADR-233, BR-4.4d-2b).
PENDING_PAIRS_CYPHER = """
// claim-reviews:pending-pairs
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status = $pending AND r.task = $pair
MATCH (k:KnowledgeEntry {fqn: r.entry_fqn})
WHERE (k.content_hash = r.entry_hash OR k.revision_seq IS NOT NULL) AND """ + read_whole("k") + """
MATCH (other:KnowledgeEntry {fqn: r.other_entry_fqn})
WHERE """ + read_whole("other") + """
RETURN r.line_fqn AS line_fqn, coalesce(r.incarnation, '1') AS incarnation,
       r.entry_fqn AS entry_fqn, r.entry_hash AS entry_hash, toString(k.updated_at) AS written_at,
       k.content_hash AS entry_hash_now, k.revision_seq IS NOT NULL AS entry_revised,
       other.fqn AS other_entry_fqn, coalesce(other.content_hash, '') AS other_entry_hash,
       toString(other.updated_at) AS other_written_at, other.revision_seq IS NOT NULL AS other_revised
"""

#: The search for an older state is pinned to a seek of the entry index (KR-22): planned on stale
#: statistics it went through the queue's status index — every pending request, the ones this
#: transaction had just raised among them, for every row — 4.6 million store accesses for a pass raising
#: 2 520 where the seek costs 74 000. ``SEEK``, for the reason `REPLACED_FROM_CYPHER` gives.
RAISE_CYPHER = """
// claim-reviews:raise
UNWIND $rows AS row
MERGE (r:ClaimReviewRequest {fqn: row.fqn})
ON CREATE SET r += row.props, r.status = $pending, r.raised_at = $now
SET r:Entity
""" + base_entity_mark("r") + """
WITH r, row, r.raised_at = $now AS created
// The older state of the SAME subject: a code task obsoletes a code task, a pair the same pair —
// asked either way round, since a pair asks about its newer entry and which one that is can change.
// An entry compared with three neighbours asks three questions, and a code task is a fourth. A
// person's request to review it now (R-KR-53) is about the entry on its line, not about one state
// of it: the newer state carries it on, the first asker and time kept.
OPTIONAL MATCH (old:ClaimReviewRequest)
USING INDEX SEEK old:ClaimReviewRequest(project_id, entry_fqn)
WHERE old.project_id = $pid
  AND old.entry_fqn IN CASE WHEN row.props.task = $pair
                            THEN [row.props.entry_fqn, row.props.other_entry_fqn]
                            ELSE [row.props.entry_fqn] END
  AND old.line_fqn = row.props.line_fqn AND old.status = $pending AND old.fqn <> r.fqn
  AND coalesce(old.task, $code) = row.props.task
  AND CASE WHEN old.entry_fqn = row.props.entry_fqn
           THEN coalesce(old.other_entry_fqn, '') = row.props.other_entry_fqn
           ELSE old.other_entry_fqn = row.props.entry_fqn END
FOREACH (o IN CASE WHEN old IS NULL THEN [] ELSE [old] END |
  SET o.status = $obsolete, o.waiting_for = null, o.obsoleted_by = r.fqn, o.obsoleted_at = $now,
      r.requested_at = coalesce(r.requested_at, o.requested_at),
      r.requested_by = coalesce(r.requested_by, o.requested_by))
RETURN count(DISTINCT CASE WHEN created THEN r END) AS raised,
       count(DISTINCT CASE WHEN NOT created THEN r END) AS already,
       count(DISTINCT old) AS obsoleted
"""

#: Pending requests the review no longer takes, closed with the cause a person reads. Only pending:
#: a leased request is in a run's hands, and the queue closes it the same way if its lease runs out.
#:
#: The seek is pinned (KR-22): on one code and one world the plan found the project's pending
#: requests by a seek of the queue's ``(project_id, status)`` index in one run and by a scan of the
#: whole index with a filter in the next — 85 681 against 90 721 store accesses at ten times the
#: volume, where every request is pending in one project; on an installation the scan reads every
#: request of every project in every status, on every project's hourly pass. ``SEEK``, for the reason
#: `REPLACED_FROM_CYPHER` gives.
#:
#: The head reads every property of the request once, into one map, so nothing past it gives the
#: planner a property of ``r`` to cache (KR-26). Read where they were used, on one code and one store
#: the planner now and then put a `CacheProperties r.line_fqn, r.entry_fqn` over the first lookup, which
#: no lookup used: two more accesses per request, 88 201 against 83 161 at ten times the volume, one
#: run in three. Scalars do not do it: `r.line_fqn AS line_fqn` is a property read too, and on the stand
#: (2026-11-02, 2 274 requests) the planner put `CacheProperties` under that projection and read all
#: five twice, 150 138 accesses; with the map, 127 398, and the same six requests closed. PROFILE does
#: not charge a map projection: the five reads a request are real and not in that 127 398.
CLOSE_OUT_OF_SCOPE_CYPHER = f"""
// claim-reviews:close-out-of-scope
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(project_id, status)
WHERE r.project_id = $pid AND r.status = $pending
WITH r, r {{.entry_fqn, .line_fqn, .other_entry_fqn, .reasons, .task}} AS props
OPTIONAL MATCH (k:KnowledgeEntry {{fqn: props.entry_fqn}})
OPTIONAL MATCH (b:Branch {{fqn: props.line_fqn}})
OPTIONAL MATCH (other:KnowledgeEntry {{fqn: props.other_entry_fqn}})
WITH r, CASE
  WHEN k IS NOT NULL AND {ticket_history("k")} THEN $cause_ticket
  WHEN {retired_only("props")} THEN $cause_retired
  WHEN k IS NOT NULL AND b IS NOT NULL AND ({dismissed_on_line("k", "b")}
       OR (other IS NOT NULL AND {dismissed_on_line("other", "b")})) THEN $cause_dismissed
  WHEN k IS NOT NULL AND b IS NOT NULL AND {kind_not_code_checked("props", "k", "b")} THEN $cause_kind
  WHEN k IS NOT NULL AND {borrowed_not_a_change("props", "k", "b")} THEN $cause_borrowed
END AS cause
WHERE cause IS NOT NULL
SET r.status = $obsolete, r.waiting_for = null, r.cause = cause, r.obsoleted_at = $now
RETURN count(r) AS closed
"""


#: The code tasks standing only because code moved, nobody asked for and nobody holds — what
#: `_close_as_checked` compares with the positions a pass found as checked (KR-14).
STANDING_CODE_MOVES_CYPHER = """
// claim-reviews:standing-code-moves
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status = $pending AND coalesce(r.task, $code) = $code
  AND r.reasons = $reasons AND r.requested_at IS NULL
RETURN r.fqn AS fqn, r.entry_fqn AS entry_fqn, r.line_fqn AS line_fqn, coalesce(r.entry_hash, '') AS entry_hash
"""

#: ``cause_at`` with the cause: the program's summary probe counts closures by when their cause was
#: written (KR-17), and this closure wrote none.
CLOSE_AS_CHECKED_CYPHER = """
// claim-reviews:close-as-checked
UNWIND $fqns AS f
MATCH (r:ClaimReviewRequest {fqn: f})
WHERE r.status = $pending
SET r.status = $obsolete, r.waiting_for = null, r.cause = $cause, r.cause_at = $now, r.obsoleted_at = $now
RETURN count(r) AS closed
"""


async def sweep_claim_reviews(
    repo: Neo4jRepository,
    *,
    project_id: str,
    quiet_window: timedelta = DEFAULT_QUIET_WINDOW,
    code_quiet_window: timedelta = DEFAULT_CODE_QUIET_WINDOW,
    now: datetime | None = None,
    serving: Serving = NO_ACTIVITY_WINDOW,
    repo_roots: Sequence[str] = (),
    reading: Reading | None = None,
) -> SweepReport:
    """Raise a request for every position whose state moved; close what review no longer takes.

    First it lifts the mark of every entry whose uncommitted work reached its line (R-KR-55), so an
    entry whose work landed is checked by this same pass; entries still waiting are not checked by
    code, and one waiting past `uncommitted.LANDING_WINDOW` is asked about (R-KR-54).
    ``repo_roots`` — the project's repository directories, for reading a writer's paths.

    ``reading`` is what the hook showed agents whole or quoted lately — the weight every request is
    raised with and every standing one is rewritten to, which the queue takes first (KR-9). Then the
    old base (KC-3.1, R-KR-07), the most weighed first. None — it could not be read — raises no
    old-base request, weighs nothing it raises and rewrites no weight, and the report says why: the
    order is the requirement.

    ``code_quiet_window`` is how long a task raised by a MOVE OF CODE waits after the commit that
    raised it (KR-6): a series of commits in one working day is then one review of the last of them,
    because a new commit replaces the standing request and the wait starts again from it. 0 is the
    behaviour before KR-6 — taken as soon as the pass raises it. The detections with no code event
    behind them (the old base, work that has not landed, a pair) are unaffected.

    ``serving.paused`` — the project's knowledge review is switched off in its settings (KC-2.18):
    nothing is raised or closed, and the project's state says since when, so its health reads «off»
    rather than «stalled». The next sweep that is not paused clears it, and — comparing states, not
    events — raises whatever changed meanwhile. Otherwise only the lines somebody works on are served
    (KR-16, `Serving`): no detection raises anything on another, and what stands there is closed.
    Detection 0 and the first comparing pass still take every live line — they raise nothing; the
    first keeps the code an entry was written on, the second marks the old base compared once.
    """
    at = now or datetime.now(UTC)
    stamp = at.isoformat()
    paused = serving.paused
    report = SweepReport(enabled_at=await _enabled_at(repo, project_id, stamp, paused=paused), paused=paused)
    if paused:
        return report
    lines = await repo.query(ACTIVE_LINES_CYPHER, pid=project_id, active=BRANCH_STATUS_ACTIVE)
    report.lines = len(lines)
    by_fqn = {str(line["fqn"]): line for line in lines}
    landing = await landed_work(repo, project_id=project_id, repo_roots=repo_roots, now=at)
    report.work_landed = landing.landed
    report.baselined, report.baselines_retaken = await _write_baselines(repo, project_id, by_fqn)
    report.pairs_initialised = await _initialise_pair_scans(repo, project_id, by_fqn, stamp)
    served, report.lines_inactive, report.closed_line_inactive = await _served_lines(
        repo, project_id, by_fqn, serving.active_days, stamp,
    )
    specs: dict[str, RequestSpec] = {}
    for spec in [
        *await _own_positions(repo, project_id, served, quiet_window, code_quiet_window, stamp, report=report),
        *await _borrowed(repo, project_id, served, quiet_window, code_quiet_window, stamp, report=report),
        *await _work_not_landed(repo, project_id, landing.overdue, served, quiet_window, report=report),
    ]:
        report.count(spec.reasons)
        known = specs.get(spec.key)
        specs[spec.key] = spec if known is None else _merged(known, spec)
    if reading is None:
        report.old_base_skipped = OLD_BASE_UNORDERED
    else:
        await _reorder_delivered(repo, project_id, reading)
        # Verdicts the old code wrote say nothing of the form they were asked in: read it from the
        # journal before the backlog asks who was checked whole (KC-2.35).
        await read_checked_whole_from_journal(repo, project_id)
        # A code task this pass raises asks the same question, and a raise of either would set the
        # other aside (`RAISE_CYPHER`): the change-driven one is kept — the lease asks it whole when
        # nobody read the entry whole (`claim_review_queue.asks_whole`).
        covered = {(s.entry_fqn, s.line_fqn) for s in specs.values() if s.task == KNOWLEDGE_REVIEW_TASK_CODE}
        for spec in await _old_base(repo, project_id, served, reading, quiet_window, covered, report):
            report.count(spec.reasons)
            specs[spec.key] = spec
    # Not a reason found: the same question, asked of the side the reviewer is told it is about.
    for spec in await _reoriented_pairs(repo, project_id, quiet_window):
        report.pairs_reoriented += 1
        specs[spec.key] = spec
    if specs:
        weighed = await _carried(repo, project_id, [_weighed(reading, s) for s in specs.values()], report)
        report.raised, report.already, report.obsoleted = await _raise(repo, project_id, weighed, stamp)
    report.closed += await _close_out_of_scope(repo, project_id, stamp)
    return report


async def _served_lines(
    repo: Neo4jRepository, project_id: str, lines: Mapping[str, Mapping[str, Any]], active_days: int, stamp: str,
) -> tuple[dict[str, Mapping[str, Any]], int, int]:
    """The lines this pass serves (KR-16), with how many it does not and how many tasks standing on those
    it closed — written on the project's review state in the same statement, for the pair listing that
    follows and for the panel; and, in the same transaction, how many of its entries are longer than one
    review reads (`OVERSIZED_CYPHER`, KR-49) — the pass's other number for the panel."""
    served = lines_worked_on(lines, active_days=active_days, now=stamp)
    idle = sorted(set(lines) - set(served))
    async with repo.write_transaction(REQUEST_LABEL) as tx:
        rows = await tx.query(
            SERVED_LINES_CYPHER, fqn=review_state_fqn(project_id), pid=project_id, served=sorted(served),
            idle=idle, pending=REQUEST_PENDING, obsolete=REQUEST_OBSOLETE,
            cause=CAUSE_LINE_INACTIVE.format(days=active_days), now=stamp,
        )
        await tx.query(OVERSIZED_CYPHER, **_oversized_params(project_id, stamp))
    return served, len(idle), int(rows[0]["closed"]) if rows else 0


def _oversized_params(project_id: str, stamp: str) -> dict[str, Any]:
    """`OVERSIZED_CYPHER` as the pass sends it — one place, so the plan gate profiles what runs."""
    return {
        "pid": project_id, "fqn": review_state_fqn(project_id),
        "history": sorted(HISTORY_TYPES), "now": stamp, "uid": "",
    }


async def _write_baselines(
    repo: Neo4jRepository, project_id: str, lines: Mapping[str, Mapping[str, Any]],
) -> tuple[int, int]:
    """Detection 0: the code each of a line's own entries was written on — ``(written, retaken)``."""
    written = retaken = 0
    budget = BASELINE_ENTRIES_PER_PASS
    for line_fqn in sorted(lines):
        line = lines[line_fqn]
        checkout, _ = line_checkout(line)
        code_known = bool(checkout) and (bool(line.get("is_base")) or bool(line.get("has_overlay")))
        after = ""
        layers, text_params = await _line_reading(repo, project_id, line) if code_known else ([], {})
        while code_known and budget > 0:
            rows = await repo.query(
                BASELINE_SCOPE_CYPHER, line_fqn=line_fqn, after=after,
                page=min(BASELINE_PAGE_ENTRIES, budget), history=sorted(HISTORY_TYPES), uid="", **text_params,
            )
            if not rows:
                break
            budget -= len(rows)
            after = str(rows[-1]["entry_fqn"])
            baselines = await _baseline_rows(repo, project_id, line, checkout, rows, layers)
            new, again = await write_baseline_positions(
                repo, project_id=project_id, line_fqn=line_fqn,
                incarnation=str(line.get("incarnation") or "1"), rows=baselines,
            )
            written += new
            retaken += again
    return written, retaken


async def _line_reading(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any],
) -> tuple[list[str], dict[str, Any]]:
    """The line's layers and the parameters its text is chosen by (`claim_line_text.line_text_scope`) — once a
    pass, not per page: on a base line every branch ever merged is a layer, and reading them is the costliest step
    of a page (ten times huge-crm: 25 991 layers)."""
    review_line = ReviewLine.of_branch(project_id, line)
    layers = await line_layers(repo, project_id=project_id, repo_id=review_line.repo_id, branch=review_line.branch)
    return list(layers), dict((await line_text_scope(repo, review_line)).params())


async def _baseline_rows(
    repo: Neo4jRepository,
    project_id: str,
    line: Mapping[str, Any],
    checkout: str,
    rows: Sequence[Mapping[str, Any]],
    layers: Sequence[str],
) -> list[BaselineRow]:
    """Each entry's code on the line: its anchors and the names in its text that resolve to one
    function or class, with their fingerprints — one resolution and one read for the whole page."""
    repo_id, branch = str(line["repo_id"]), str(line["name"])
    names = {str(row["entry_fqn"]): names_in_text(str(row.get("text") or "")) for row in rows}
    resolution = await resolve_names_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch,
        names=sorted({name for found in names.values() for name in found}), layers=layers,
    )
    files = {str(row["entry_fqn"]): tuple(str(f) for f in row.get("files") or () if f) for row in rows}
    identities = {
        str(row["entry_fqn"]): sorted({
            *(entity_identity(str(fqn), project_id) for fqn in row.get("anchors") or () if fqn),
            *(entity_identity(fqn, project_id) for fqn in files[str(row["entry_fqn"])]),
            *(resolution.resolved[n] for n in names[str(row["entry_fqn"])] if n in resolution.resolved),
        })
        for row in rows
    }
    present = await described_commit.signable(repo, project_id, line, checkout, await fingerprints_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch,
        identities=sorted({i for found in identities.values() for i in found}), layers=layers,
    ))
    fine = {
        entry: {i: fp for i in found if (fp := present.get(i)) is not None} for entry, found in identities.items()
    }
    # An entry that names no code is measured by the files of the whole parts it is bound to (R-KR-57).
    wide = {
        str(row["entry_fqn"]): tuple(str(w) for w in row.get("wide") or () if w)
        for row in rows if not fine[str(row["entry_fqn"])]
    }
    stand_in = await described_commit.signable_by_entry(repo, project_id, line, checkout, await stand_in_code(
        repo, project_id=project_id, repo_id=repo_id, branch=branch,
        roots={entry: found for entry, found in wide.items() if found}, layers=layers,
    ))
    baselines = []
    for row in rows:
        entry_fqn = str(row["entry_fqn"])
        measured = fine[entry_fqn] or stand_in.get(entry_fqn, {})
        unresolved = sorted({
            *(n for n in names[entry_fqn] if n not in resolution.resolved),
            *(n for n in names[entry_fqn] if n in resolution.resolved and resolution.resolved[n] not in present),
        })
        held = row.get("claim")
        if held is None:
            baselines.append(BaselineRow(
                entry_fqn=entry_fqn, entry_hash=str(row.get("content_hash") or ""),
                check=CodeCheck(commit=checkout, fingerprints=measured, unresolved_names=tuple(unresolved)),
                files=files[entry_fqn], wide=wide.get(entry_fqn, ()),
            ))
            continue
        claim = stored_claim(held, str(line["fqn"]))
        no_verdict = verdictless(claim)
        # A stand-in is for no code (R-KR-57): once the entry names code, its files leave the position.
        carried = {} if fine[entry_fqn] and held.get("baseline_wide") else claim.check.fingerprints
        if claim.check.commit:
            # An edited text: the code it was written on stays what the symbols it already named
            # are measured from; a symbol it names now for the first time is measured from here.
            check = CodeCheck(
                commit=claim.check.commit,
                fingerprints={**measured, **carried},
                unresolved_names=tuple(unresolved),
            )
        else:
            check = CodeCheck(commit=checkout, fingerprints=measured, unresolved_names=tuple(unresolved))
        baselines.append(BaselineRow(
            entry_fqn=entry_fqn,
            # A position a pair task wrote keeps the text it was reviewed on; one with no verdict
            # follows the entry's text, which is what its code is taken for.
            entry_hash=str(row.get("content_hash") or "") if no_verdict else claim.entry_hash,
            check=check,
            read_hash=claim.state_hash,
            kept={} if no_verdict else dict(held),
            files=files[entry_fqn],
            wide=wide.get(entry_fqn, ()),
        ))
    return baselines


def _close_out_of_scope_params(project_id: str, stamp: str) -> dict[str, Any]:
    """The parameters `CLOSE_OUT_OF_SCOPE_CYPHER` runs with — one place, so the plan gate of KR-22
    profiles the statement as the sweep sends it."""
    return {
        "pid": project_id, "now": stamp, "pending": REQUEST_PENDING, "obsolete": REQUEST_OBSOLETE,
        "retired": sorted(RETIRED_REASONS), "cause_ticket": CAUSE_TICKET_HISTORY,
        "cause_retired": CAUSE_SAVE_IS_NOT_A_CHECK, "cause_dismissed": CAUSE_DISMISSED,
        "cause_borrowed": CAUSE_BORROWED_NOT_A_CHANGE, "cause_kind": CAUSE_KIND_NOT_CODE_CHECKED,
    }


async def _close_out_of_scope(repo: Neo4jRepository, project_id: str, stamp: str) -> int:
    async with repo.write_transaction(REQUEST_LABEL) as tx:
        rows = await tx.query(CLOSE_OUT_OF_SCOPE_CYPHER, **_close_out_of_scope_params(project_id, stamp))
    return int(rows[0]["closed"]) if rows else 0


async def _enabled_at(repo: Neo4jRepository, project_id: str, stamp: str, *, paused: bool = False) -> str:
    async with repo.write_transaction(STATE_LABEL) as tx:
        rows = await tx.query(
            STATE_CYPHER, fqn=review_state_fqn(project_id), pid=project_id, now=stamp, paused=paused,
        )
    return str(rows[0]["enabled_at"]) if rows else stamp


def verdictless(claim: StoredClaim) -> bool:
    """A position no review gave a verdict on: written for the code its entry was written on
    (detection 0) and never reviewed since — no kind, no review run."""
    return not claim.kind and not claim.provenance.review_run


def dismissed(claim: StoredClaim, content_hash: str, *, replaced_here: bool) -> bool:
    """Review already set this entry aside on the line, and its text has not changed since (R-KR-49).

    Set aside is marked outdated — a description the code at least as new as the entry
    contradicts — or replaced by a position the line reads. A decision the code departs from is not
    set aside: the code may come back to it. A disputed entry is not set aside: the dispute is the
    reader's to weigh. Any change to the entry's text makes it reviewable again.
    """
    if claim.entry_hash != content_hash:
        return False
    return replaced_here or claim.outdated


async def replaced_on(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], claims: Sequence[StoredClaim],
) -> set[str]:
    """The given positions that a position the line reads replaces — each judged against the line's
    reach, walked only when some position is replaced anywhere."""
    if not claims:
        return set()
    rows = await repo.query(REPLACED_FROM_CYPHER, claim_fqns=[claim.fqn for claim in claims])
    sources = {str(row["fqn"]): {str(b) for b in row.get("lines") or []} for row in rows}
    if not any(sources.values()):
        return set()
    hops = await _hops(repo, project_id, line)
    return {fqn for fqn, from_lines in sources.items() if from_lines & set(hops)}


_Item = TypeVar("_Item")


def _code_checked(
    items: Sequence[_Item], *, key: Callable[[_Item], str], report: SweepReport,
) -> list[_Item]:
    """``items`` whose position kind the code checks, counting the rest (R-KR-58, KR-7).

    Applied BEFORE the comparison a detection would make, so a position the rule exempts costs
    nothing beyond the row that carried it — and so `SweepReport.kind_exempt` counts the positions
    passed over rather than the requests that would have followed.
    """
    kept = [item for item in items if code_checks_kind(key(item))]
    report.kind_exempt += len(items) - len(kept)
    return kept


async def _own_positions(
    repo: Neo4jRepository,
    project_id: str,
    lines: Mapping[str, Mapping[str, Any]],
    quiet_window: timedelta,
    code_quiet_window: timedelta = timedelta(0),
    stamp: str = "",
    *,
    report: SweepReport,
) -> list[RequestSpec]:
    """Detection 1: each active line's own positions against the code as it is now — except what
    review already set aside (R-KR-49) and what the code does not check (R-KR-58). The commit the
    line stands on times the code window and is what the request says the change happened at (KR-6).
    A position whose code is the code it was checked on raises nothing, and the code task still
    standing about it from before is closed (`_close_as_checked`, KR-14).
    """
    rows = await repo.query(OWN_POSITIONS_CYPHER, line_fqns=sorted(lines), uid="")
    by_line: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        by_line.setdefault(str(row["line_fqn"]), []).append(row)
    specs: list[RequestSpec] = []
    settled: list[tuple[str, str, str]] = []
    waits = _Waits(quiet_window, code_quiet_window, stamp)
    for line_fqn, held in by_line.items():
        line = lines[line_fqn]
        positions = await on_the_line_s_text(repo, ReviewLine.of_branch(project_id, line), held)
        claims = await _reviewable(repo, project_id, line, positions, report)
        now_code = await _code_on(repo, project_id, line, [claim for claim, _ in claims])
        raised, as_checked = _line_requests(claims, _LineCode(line, now_code, *line_checkout(line)), waits)
        specs.extend(raised)
        settled.extend(as_checked)
    report.closed += await _close_as_checked(repo, project_id, settled, stamp)
    return specs


async def _reviewable(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], positions: Sequence[Mapping[str, Any]],
    report: SweepReport,
) -> list[tuple[StoredClaim, Mapping[str, Any]]]:
    """One line's own positions the code checks (R-KR-58) that review has not set aside (R-KR-49)."""
    claims = [(stored_claim(row["claim"], str(line["fqn"])), row) for row in positions]
    claims = _code_checked(claims, key=lambda pair: pair[0].kind, report=report)
    replaced = await replaced_on(repo, project_id, line, [claim for claim, _ in claims])
    return [
        (claim, row) for claim, row in claims
        if not dismissed(claim, str(row.get("content_hash") or ""), replaced_here=claim.fqn in replaced)
    ]


def _line_requests(
    claims: Sequence[tuple[StoredClaim, Mapping[str, Any]]], code: _LineCode, waits: _Waits,
) -> tuple[list[RequestSpec], list[tuple[str, str, str]]]:
    """The requests one line's positions raise — and, as ``(entry, line, entry hash)``, the positions
    whose code is the code their verdict was checked on, about the text it was given on. A position
    with no verdict is never one: a task standing about an entry nobody reviewed still asks a real
    question (the old base's, KC-3.1)."""
    raised: list[RequestSpec] = []
    as_checked: list[tuple[str, str, str]] = []
    for claim, row in claims:
        spec = _own_request(claim, row, code, waits)
        if spec is not None:
            raised.append(spec)
        elif not verdictless(claim) and claim.entry_hash == str(row.get("content_hash") or ""):
            as_checked.append((claim.entry_fqn, str(code.line["fqn"]), claim.entry_hash))
    return raised, as_checked


async def _close_as_checked(
    repo: Neo4jRepository, project_id: str, settled: Sequence[tuple[str, str, str]], stamp: str,
) -> int:
    """Close each code task raised only because code moved, about a position whose code is again the
    code its verdict was checked on — and about the same text (KR-14). It asks whether the verdict
    holds on moved code, and nothing moved: a check completed from git after the task was raised, or
    code that returned. A person's request (R-KR-53) and a task with a reason of its own stand.

    Read first, then closed by address: a pass settles nearly every position it reads, and only a
    handful has a task standing; a request leased since the read is in a run's hands and stays."""
    if not settled:
        return 0
    standing = await repo.query(
        STANDING_CODE_MOVES_CYPHER, pid=project_id, pending=REQUEST_PENDING, code=KNOWLEDGE_REVIEW_TASK_CODE,
        reasons=[REASON_CODE_CHANGED],
    )
    keys = set(settled)
    moot = [str(r["fqn"]) for r in standing if (r["entry_fqn"], r["line_fqn"], r["entry_hash"]) in keys]
    if not moot:
        return 0
    async with repo.write_transaction(REQUEST_LABEL) as tx:
        rows = await tx.query(
            CLOSE_AS_CHECKED_CYPHER, fqns=moot, pending=REQUEST_PENDING, obsolete=REQUEST_OBSOLETE,
            cause=CAUSE_CODE_AS_CHECKED, now=stamp,
        )
    return int(rows[0]["closed"]) if rows else 0


@dataclass(frozen=True)
class _LineCode:
    """One line's code as detection 1 compares its positions with it: the fingerprints of their
    identities there, and the commit a review — or a carry — would stand on (`line_checkout`)."""

    line: Mapping[str, Any]
    now_code: Mapping[str, str | None]
    checkout: str
    committed_at: str


@dataclass(frozen=True)
class _Waits:
    """The windows a raised request waits out (R-KR-01, KR-6), and the pass's own moment."""

    quiet_window: timedelta
    code_quiet_window: timedelta
    stamp: str


def _own_request(
    claim: StoredClaim, row: Mapping[str, Any], code: _LineCode, waits: _Waits,
) -> RequestSpec | None:
    """The request one own position's moved code raises, or None — offered to the carry when the move
    is a code change alone, over the text the verdict read, outside what it read (KR-12)."""
    reasons = []
    identities = list(claim.check.fingerprints)
    signature = code_signature(identities, code.now_code)
    if signature != code_signature(identities, claim.check.fingerprints):
        reasons.append(REASON_CODE_CHANGED)
        # A check never compared in part is another state than any request answered (KR-14).
        signature = code_signature(identities, awaiting_comparison(claim.check, code.now_code))
    if code_caught_up(claim, code.checkout, code.committed_at):
        reasons.append(REASON_CODE_CAUGHT_UP)
        # The same code under another commit is another state: the key names the commit.
        signature = _digest(f"{signature}@{code.checkout}")
    if not reasons:
        return None
    content_hash = str(row.get("content_hash") or "")
    spec = _spec(
        claim.entry_fqn, code.line, content_hash, signature, tuple(reasons), str(row.get("updated_at") or ""),
        waits.quiet_window, code.committed_at, waits.code_quiet_window, waits.stamp,
    )
    offered = reasons == [REASON_CODE_CHANGED] and claim.entry_hash == content_hash
    candidate = carry_candidate(claim, code.now_code) if offered else None
    if candidate is None:
        return spec
    return replace(spec, carry_candidate=candidate, carry_sha=code.checkout, carry_prev_holds=not claim.diverges_since)


async def _carried(
    repo: Neo4jRepository, project_id: str, specs: list[RequestSpec], report: SweepReport,
) -> list[RequestSpec]:
    """Each shift offered to the carry, marked a holdout (one in `CARRY_HOLDOUT_EVERY`, by its key) or
    a candidate — none while the project's last holdouts disagree with the carries they stood for
    (`claim_carry.carry_paused`): then every shift is asked, as before KR-12 (KR-12)."""
    agreement = (await carry_agreements(repo, [project_id])).get(project_id, CarryAgreement())
    report.carry_answered, report.carry_agreed = agreement.answered, agreement.agreed
    report.carry_paused = carry_paused(agreement)
    marked: list[RequestSpec] = []
    for spec in specs:
        if report.carry_paused or spec.carry_candidate is None or spec.reasons != (REASON_CODE_CHANGED,):
            marked.append(spec)
        elif holdout(spec.key):
            report.carry_holdouts += 1
            marked.append(replace(spec, carry=CARRY_HOLDOUT))
        else:
            report.carry_candidates += 1
            marked.append(replace(spec, carry=CARRY_CANDIDATE))
    return marked


async def _code_checked_pairs(
    repo: Neo4jRepository, work: Sequence[OverdueWork], *, report: SweepReport,
) -> list[OverdueWork]:
    """``work`` whose (entry, line) holds no position of a kind the code does not check (R-KR-58).
    A pair with no position at all is kept: nothing has said what the entry is yet."""
    rows = await repo.query(
        POSITION_KINDS_CYPHER,
        pairs=[{"entry": item.entry_fqn, "line": item.line_fqn} for item in work],
    )
    kinds = {(str(row["entry_fqn"]), str(row["line_fqn"])): str(row["kind"] or "") for row in rows}
    return _code_checked(
        list(work), key=lambda item: kinds.get((item.entry_fqn, item.line_fqn), ""), report=report,
    )


async def _work_not_landed(
    repo: Neo4jRepository,
    project_id: str,
    overdue: Sequence[OverdueWork],
    lines: Mapping[str, Mapping[str, Any]],
    quiet_window: timedelta,
    *,
    report: SweepReport,
) -> list[RequestSpec]:
    """R-KR-54: a code task for each entry whose uncommitted work has not reached its active line in
    seven days. One request per text, line and commit its writer stood on — a pass that finds it
    still waiting finds it already asked.

    The entry may hold a position on that line, and a kind the code does not check takes no task
    here either (R-KR-58) — this detection starts from the WORK, not from a position, so the kind is
    read for the pairs it reaches rather than carried in.
    """
    on_lines = [work for work in overdue if work.line_fqn in lines]
    if not on_lines:
        return []
    on_lines = await _code_checked_pairs(repo, on_lines, report=report)
    if not on_lines:
        return []
    heads = await repo.query(ENTRY_STATES_CYPHER, entry_fqns=sorted({w.entry_fqn for w in on_lines}), uid="")
    asked = {(w.line_fqn, w.entry_fqn) for w in on_lines}
    states = await claim_line_text.states_on_lines(repo, project_id, lines, heads, asked)
    return [
        _spec(
            work.entry_fqn, lines[work.line_fqn], str(state.get("content_hash") or ""),
            _digest(f"{REASON_WORK_NOT_LANDED}@{work.over}"), (REASON_WORK_NOT_LANDED,),
            str(state.get("updated_at") or ""), quiet_window,
        )
        for work in on_lines if (state := states.get((work.line_fqn, work.entry_fqn))) is not None
    ]


async def _old_base(
    repo: Neo4jRepository,
    project_id: str,
    lines: Mapping[str, Mapping[str, Any]],
    reading: Reading,
    quiet_window: timedelta,
    covered: Collection[tuple[str, str]],
    report: SweepReport,
) -> list[RequestSpec]:
    """The old base (KC-3.1, R-KR-07): a code task with no diff for each entry of a base line that no
    review has given a verdict there — the most delivered first, at most `OLD_BASE_ENTRIES_PER_PASS`.

    Only at a line commit no older than the entry's last edit: an entry is written from a working tree,
    and older code may not hold what it describes yet (R-KR-01) — such an entry, and one whose order is
    unknown, waits. ``covered`` — the (entry, line) pairs this pass already asks a code task about.
    """
    found: list[tuple[RequestSpec, str]] = []
    for line_fqn in sorted(lines):
        line = lines[line_fqn]
        checkout, committed_at = line_checkout(line)
        if not line.get("is_base") or not checkout:
            continue
        rows = await repo.query(OLD_BASE_SCOPE_CYPHER, **await old_base_params(repo, project_id, line))
        for row in rows:
            entry_fqn, updated_at = str(row["entry_fqn"]), str(row.get("updated_at") or "")
            if (entry_fqn, line_fqn) in covered:
                continue
            if code_predates_claim(committed_at, updated_at) is not False:
                report.old_base_waiting += 1
                continue
            reason = str(row["reason"])
            # A verdict the code does not check does not become checkable by being asked whole
            # (R-KR-58). The old base itself is never exempt: with no verdict there is no kind yet,
            # and that first check is what says one.
            kinds = [str(kind) for kind in row.get("kinds") or ()]
            if reason == REASON_CHANGE_CHECKED_ONLY and not any(map(code_checks_kind, kinds)):
                report.kind_exempt += 1
                continue
            spec = _spec(
                entry_fqn, line, str(row.get("content_hash") or ""), reason, (reason,), updated_at,
                quiet_window,
            )
            found.append((_weighed(reading, spec), updated_at))
    # Equal counts: the entry edited longest ago first — the likeliest to have drifted from its code.
    found.sort(key=lambda item: (-(item[0].delivered or 0), item[1], item[0].entry_fqn, item[0].line_fqn))
    report.old_base_left = max(len(found) - OLD_BASE_ENTRIES_PER_PASS, 0)
    return [spec for spec, _ in found[:OLD_BASE_ENTRIES_PER_PASS]]


async def old_base_params(repo: Neo4jRepository, project_id: str, line: Mapping[str, Any]) -> dict[str, Any]:
    """`OLD_BASE_SCOPE_CYPHER` as the pass sends it for ``line``, its text chosen by the line's own scope."""
    scope = await line_text_scope(repo, ReviewLine.of_branch(project_id, line))
    return {"line_fqn": str(line["fqn"]), "pid": project_id, "history": sorted(HISTORY_TYPES), "uid": "",
            "old_base": REASON_OLD_BASE, "change_checked_only": REASON_CHANGE_CHECKED_ONLY, "pending": REQUEST_PENDING,
            "leased": REQUEST_LEASED, "code": KNOWLEDGE_REVIEW_TASK_CODE, **scope.params()}


_Weighed = TypeVar("_Weighed", "RequestSpec", "PairSpec")


def _weighed(reading: Reading | None, spec: _Weighed) -> _Weighed:
    """``spec`` carrying its entry's weight (KR-9) — the one place a raise is weighed, whatever the
    detection; with no reading it carries none, and none is written."""
    if reading is None:
        return spec
    delivered = reading.of(spec.entry_fqn)
    pair_delivered = max(delivered, reading.of(spec.other_entry_fqn)) if spec.other_entry_fqn else None
    return replace(spec, delivered=delivered, pair_delivered=pair_delivered)


#: Positions holding a code verdict that does not say the form it was asked in — written before
#: KC-2.35, or answered after it from a request leased before it — read from the journal: whole when
#: a delta still standing on the position answered a request asked whole (an old-base request, the
#: only task the old code asked with no diff, or one the lease stamped `asked_whole`); otherwise a
#: change check. "" is how a state with nothing to say stores it, like every empty field.
CHECKED_WHOLE_FROM_JOURNAL_CYPHER = """
// claim-reviews:checked-whole-from-journal
MATCH (c:KnowledgeClaim)
WHERE c.project_id = $pid AND coalesce(c.kind, '') <> '' AND coalesce(c.checked_whole, '') = ''
CALL (c) {
    OPTIONAL MATCH (d:ClaimDelta {claim_fqn: c.fqn})
    WHERE coalesce(d.undone_at, '') = '' AND coalesce(d.undoes, '') = ''
      AND EXISTS {
          MATCH (r:ClaimReviewRequest {fqn: d.request_fqn})
          WHERE r.reasons = [$old_base] OR toLower(toString(r.asked_whole)) = 'true' }
    RETURN count(d) > 0 AS whole
}
SET c.checked_whole = CASE WHEN whole THEN 'true' ELSE 'false' END
RETURN count(c) AS read, count(CASE WHEN whole THEN 1 END) AS whole
"""


async def read_checked_whole_from_journal(repo: Neo4jRepository, project_id: str) -> int:
    """Give every position a code verdict left without its form the form the journal shows
    (KC-2.35). Returns how many were read; 0 once the old code's positions are all read.

    WHAT IT CANNOT SEE: a position written by a pair task over a copied verdict has no code delta of
    its own, and reads as a change check — it is asked whole once more than it needed. The stored
    ``state_hash`` is left as the journal's last delta wrote it, so undo still matches: the field is
    hashed only when a state sets it (`claims.state_hash`).
    """
    rows = await repo.query(CHECKED_WHOLE_FROM_JOURNAL_CYPHER, pid=project_id, old_base=REASON_OLD_BASE)
    read = int(rows[0]["read"]) if rows else 0
    if read:
        logger.info(
            "Read the form of %d earlier code verdicts from the journal for project %s: %d whole, %d a "
            "change check only (KC-2.35)", read, project_id, int(rows[0]["whole"]), read - int(rows[0]["whole"]),
        )
    return read


async def _reorder_delivered(repo: Neo4jRepository, project_id: str, reading: Reading) -> int:
    """Rewrite the weight of every standing request whose entry was shown since — of every reason,
    not only the base's backlog (KR-9): the queue follows the reading, not the count at the hour a
    request was raised. Only what moved is written, so a first pass over a queue raised before
    weights existed writes no zeros. The days the weights cover go on the project's review state,
    for the queue's page. Returns how many requests moved."""
    rows = await repo.query(
        STANDING_WEIGHTS_CYPHER, pid=project_id, pending=REQUEST_PENDING, leased=REQUEST_LEASED,
    )
    moved = [update for row in rows if (update := _changed_weights(row, reading)) is not None]
    async with repo.write_transaction(REQUEST_LABEL, STATE_LABEL) as tx:
        await tx.query(SET_DELIVERY_WINDOW_CYPHER, fqn=review_state_fqn(project_id), days=reading.window_days)
        for start in range(0, len(moved), RAISE_STATEMENT_ROWS):
            await tx.query(SET_DELIVERED_CYPHER, rows=moved[start:start + RAISE_STATEMENT_ROWS])
    return len(moved)


def _changed_weights(row: Mapping[str, Any], reading: Reading) -> dict[str, Any] | None:
    delivered = reading.of(str(row["entry_fqn"]))
    other = row.get("other_entry_fqn")
    pair_delivered = max(delivered, reading.of(str(other))) if other else None
    if delivered == int(row["delivered"]) and (pair_delivered or 0) == int(row.get("pair_delivered") or 0):
        return None
    return {"fqn": str(row["fqn"]), "delivered": delivered, "pair_delivered": pair_delivered}


async def _borrowed(
    repo: Neo4jRepository,
    project_id: str,
    lines: Mapping[str, Mapping[str, Any]],
    quiet_window: timedelta,
    code_quiet_window: timedelta = timedelta(0),
    stamp: str = "",
    *,
    report: SweepReport,
) -> list[RequestSpec]:
    """Detection 2: positions a line reads from another line, against this line's code — except what
    the code does not check (R-KR-58). The code window is timed from the commit THIS line stands on —
    the code the comparison is about (KR-6)."""
    merged = {
        str(row["line_fqn"]): [str(s) for s in row.get("sources") or ()]
        for row in await repo.query(MERGED_IN_CYPHER, line_fqns=sorted(lines))
    }
    specs: list[RequestSpec] = []
    for line_fqn, line in lines.items():
        entries: set[str] = set()
        if merged.get(line_fqn):
            entries.update(
                str(row["entry_fqn"]) for row in await repo.query(
                    POSITIONS_ON_LINES_CYPHER, line_fqns=merged[line_fqn], uid="",
                )
            )
        if line.get("has_overlay"):
            overlay = overlay_project_id(
                project_id, branch_overlay_key(str(line["repo_id"]), str(line["name"])),
            )
            entries.update(
                str(row["entry_fqn"]) for row in await repo.query(
                    OVERLAY_ANCHORED_CYPHER, overlay=overlay, pid=project_id, uid="",
                )
            )
        if not entries:
            continue
        hops = await _hops(repo, project_id, line)
        positions = await entry_positions(repo, sorted(entries), hops)
        merged_here = set(merged.get(line_fqn) or ())
        borrowed = _code_checked(
            [
                claim for claim, _ in positions.values()
                if claim.line_fqn != line_fqn and borrowed_asks_review(claim, line, merged_here)
            ],
            key=lambda claim: claim.kind, report=report,
        )
        if not borrowed:
            continue
        heads = await repo.query(ENTRY_STATES_CYPHER, entry_fqns=sorted({c.entry_fqn for c in borrowed}), uid="")
        states = await claim_line_text.states_on_line(repo, ReviewLine.of_branch(project_id, line), heads)
        replaced = await replaced_on(repo, project_id, line, borrowed)
        borrowed = [
            claim for claim in borrowed
            if (state := states.get(claim.entry_fqn)) is not None
            and not dismissed(
                claim, str(state.get("content_hash") or ""), replaced_here=claim.fqn in replaced,
            )
        ]
        if not borrowed:
            continue
        now_code = await _code_on(repo, project_id, line, borrowed)
        code = _LineCode(line, now_code, *line_checkout(line))
        specs += _borrowed_requests(borrowed, states, code, _Waits(quiet_window, code_quiet_window, stamp), report)
    return specs


def _borrowed_requests(
    claims: Sequence[StoredClaim], states: Mapping[str, Mapping[str, Any]], code: _LineCode, waits: _Waits,
    report: SweepReport,
) -> list[RequestSpec]:
    """The requests one line's borrowed positions raise — none for a position checked on the very commit
    the line stands on (KR-17): two lines on one commit hold the same code, so a difference between the
    fingerprints the graph gives for them is the graph's, not the code's (`borrowed_same_commit`). The
    code window is timed from the commit THIS line stands on (KR-6)."""
    specs: list[RequestSpec] = []
    for claim in claims:
        state = states.get(claim.entry_fqn)
        identities = list(claim.check.fingerprints)
        signature = code_signature(identities, code.now_code)
        if state is None or signature == code_signature(identities, claim.check.fingerprints):
            continue
        if code.checkout and claim.check.commit == code.checkout:
            report.borrowed_same_commit += 1
            continue
        specs.append(_spec(
            claim.entry_fqn, code.line, str(state.get("content_hash") or ""), signature, (REASON_BORROWED,), "",
            waits.quiet_window, code.committed_at, waits.code_quiet_window, waits.stamp,
        ))
    return specs


async def _hops(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any],
) -> dict[str, int]:
    return await visibility.reader_lines(
        repo, project_id=project_id, repo_id=str(line["repo_id"]), branch=str(line["name"]),
    )


async def _code_on(
    repo: Neo4jRepository,
    project_id: str,
    line: Mapping[str, Any],
    claims: Sequence[StoredClaim],
) -> dict[str, str | None]:
    identities = sorted({identity for claim in claims for identity in claim.check.fingerprints})
    if not identities:
        return {}
    return await fingerprints_on_line(
        repo, project_id=project_id, repo_id=str(line["repo_id"]), branch=str(line["name"]),
        identities=identities,
    )


def _spec(
    entry_fqn: str,
    line: Mapping[str, Any],
    entry_hash: str,
    signature: str,
    reasons: tuple[str, ...],
    updated_at: str,
    quiet_window: timedelta,
    code_at: str = "",
    code_quiet_window: timedelta = timedelta(0),
    stamp: str = "",
) -> RequestSpec:
    """A code task about one entry on one line.

    ``code_at`` — the commit the line stands on, for the code window (KR-6); it is also what the
    request says the change happened AT, so the health page and the queue's order read the commit
    rather than the pass that noticed it. A detection with no code event behind it leaves both out.
    """
    return RequestSpec(
        entry_fqn=entry_fqn,
        line_fqn=str(line["fqn"]),
        incarnation=str(line.get("incarnation") or "1"),
        entry_hash=entry_hash,
        code_signature=signature,
        reasons=reasons,
        not_before=_not_before(updated_at, quiet_window, code_at, code_quiet_window, stamp),
        event_at=_utc(code_at),
    )


def _utc(stamp: str) -> str:
    """``stamp`` as UTC ISO-8601, or "" when it cannot be read — never a guess."""
    try:
        moment = datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        return ""
    if moment is None:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat()


def _not_before(
    updated_at: str,
    quiet_window: timedelta,
    code_at: str = "",
    code_quiet_window: timedelta = timedelta(0),
    stamp: str = "",
) -> str:
    """When this request may be taken: the LATER of its two quiet windows, "" for no wait.

    Two events can put a request here, and each gets its own window (KR-6):

    * the entry was edited — ``updated_at + quiet_window`` (R-KR-01);
    * the code under it moved — ``code_at + code_quiet_window``, where ``code_at`` is the commit the
      line now stands on (`line_checkout`).

    A max, never a min: each window promises nothing is asked before it, and the shorter one cannot
    release the longer. A detection with no code event behind it — the old base, work that has not
    landed, a pair — calls this with two arguments and gets exactly what it got before.

    ``stamp`` is the moment of the sweep pass, and it is the base whenever the commit's own time
    cannot be used — the line does not carry one (an overlay older than the tip: `line_checkout`
    answers "") or carries something unreadable. It is handed IN rather than read off the clock
    here, so two detections of one pass cannot disagree about when "now" was. With neither a
    readable commit nor a stamp there is no wait: a guess would be a delay nobody could explain.
    """
    waits = [_after(updated_at, quiet_window)]
    if code_quiet_window:
        from_code = _after(code_at, code_quiet_window)
        waits.append(from_code if from_code is not None else _after(stamp, code_quiet_window))
    due = [moment for moment in waits if moment is not None]
    return max(due).astimezone(UTC).isoformat() if due else ""


def _after(moment: str, window: timedelta) -> datetime | None:
    """``moment`` plus ``window``, or None when ``moment`` cannot be read — never a guess."""
    if not moment:
        return None
    try:
        at = datetime.fromisoformat(moment)
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at + window


def _merged(known: RequestSpec, found: RequestSpec) -> RequestSpec:
    """Two detections that found the same state: one request, every reason."""
    reasons = tuple(dict.fromkeys([*known.reasons, *found.reasons]))
    not_before = max(known.not_before, found.not_before)
    events = [e for e in (known.event_at, found.event_at) if e]
    return replace(known, reasons=reasons, not_before=not_before, event_at=min(events) if events else "")


async def _raise(
    repo: Neo4jRepository, project_id: str, specs: list[RequestSpec], stamp: str,
) -> tuple[int, int, int]:
    raised = already = obsoleted = 0
    async with repo.write_transaction(REQUEST_LABEL) as tx:
        for start in range(0, len(specs), RAISE_STATEMENT_ROWS):
            rows = [
                {"fqn": request_fqn(project_id, spec), "props": _request_props(project_id, spec, stamp)}
                for spec in specs[start:start + RAISE_STATEMENT_ROWS]
            ]
            result = await tx.query(
                RAISE_CYPHER, rows=rows, pid=project_id, now=stamp,
                pending=REQUEST_PENDING, obsolete=REQUEST_OBSOLETE, code=KNOWLEDGE_REVIEW_TASK_CODE,
                pair=KNOWLEDGE_REVIEW_TASK_PAIR,
            )
            if result:
                raised += int(result[0].get("raised") or 0)
                already += int(result[0].get("already") or 0)
                obsoleted += int(result[0].get("obsoleted") or 0)
    return raised, already, obsoleted


def _request_props(project_id: str, spec: RequestSpec, stamp: str) -> dict[str, Any]:
    """What a raise writes on a NEW request — set on create only (`RAISE_CYPHER`): the request is
    about the change it was raised for, not about a later sweep that saw it again."""
    return {
        "project_id": project_id,
        "entry_fqn": spec.entry_fqn,
        "line_fqn": spec.line_fqn,
        "incarnation": spec.incarnation,
        "entry_hash": spec.entry_hash,
        "code_signature": spec.code_signature,
        "reasons": list(spec.reasons),
        "task": spec.task,
        "other_entry_fqn": spec.other_entry_fqn,
        "not_before": spec.not_before,
        "event_at": spec.event_at or stamp,
        # Weighed or not, by the pass (`_weighed`): the queue takes the weighed first (KR-9).
        "delivered": spec.delivered,
        "pair_delivered": spec.pair_delivered,
        # Offered to the carry or held out (`_carried`, KR-12): what the orchestrator lists and what a
        # holdout's answer is compared with. A boolean as the graph spells it.
        **({
            "carry": spec.carry, "carry_sha": spec.carry_sha,
            "carry_prev_holds": json.dumps(spec.carry_prev_holds),
        } if spec.carry else {}),
    }


def the_other_is_newer(written_at: str, entry_fqn: str, other_written_at: str, other_entry_fqn: str) -> bool:
    """Whether a pair task about ``entry`` and ``other`` asks about the OTHER one — the one rule of
    which side of a pair is asked about (R-KR-50), for the live queue and the measurement alike.

    What it does not do: decide when either time is unknown. Then the side given stands, because
    no order can be said; every entry carries its edit time (`upsert_node` stamps it), so this is
    a caller that did not read it. Nor does it see a time move after the request is raised: an
    edit moves the text, and the edited entry is compared again; a write that moves only the time
    (`record_knowledge_provenance`) is caught by the next sweep (`_reoriented_pairs`), and a run
    leased before that sweep reads the label against the new time.

    The reviewer is told the entry asked about is the NEWER one, with both dates
    (`knowledge_review._pair_block`), and reads its answer from that side — «replaces» is the
    newer entry replacing the older. So the entry edited later is asked about; at one instant, the
    address that sorts last, the same way whichever order the two arrive in.
    """
    mine, theirs = _moment(written_at), _moment(other_written_at)
    if mine is None or theirs is None:
        return False
    return (theirs, other_entry_fqn) > (mine, entry_fqn)


def _moment(stamp: str) -> datetime | None:
    """``stamp`` as an aware instant, or None when it cannot be read — never a guess."""
    moment = _utc(stamp)
    return datetime.fromisoformat(moment) if moment else None


@dataclass(frozen=True)
class PairSpec:
    """Two entries of a line that resemble each other — what a pair task asks about. The task asks
    about the newer (`newer_first`); `raise_pair_reviews` turns every spec that way round."""

    entry_fqn: str
    entry_hash: str
    other_entry_fqn: str
    other_entry_hash: str
    #: When each entry was last edited. The request waits out the quiet window from the newer edit.
    written_at: str = ""
    other_written_at: str = ""
    #: The weight of the entry it asks about (KR-9, `_weighed`) — set once it is turned newer first,
    #: and dropped by a turn, which asks about the other entry. None — no reading.
    delivered: int | None = None
    pair_delivered: int | None = None

    def newer_first(self) -> PairSpec:
        """This pair asking about its newer entry (`the_other_is_newer`)."""
        if not the_other_is_newer(self.written_at, self.entry_fqn, self.other_written_at, self.other_entry_fqn):
            return self
        return PairSpec(
            entry_fqn=self.other_entry_fqn, entry_hash=self.other_entry_hash,
            other_entry_fqn=self.entry_fqn, other_entry_hash=self.entry_hash,
            written_at=self.other_written_at, other_written_at=self.written_at,
            pair_delivered=self.pair_delivered,
        )


def _pair_request(pair: PairSpec, line: Mapping[str, Any], quiet_window: timedelta) -> RequestSpec:
    """The request a pair task is, asking about its newer entry — the one spelling of one."""
    pair = pair.newer_first()
    return RequestSpec(
        entry_fqn=pair.entry_fqn,
        line_fqn=str(line["fqn"]),
        incarnation=str(line.get("incarnation") or "1"),
        entry_hash=pair.entry_hash,
        code_signature="",
        reasons=(REASON_SIMILAR_ENTRY,),
        not_before=_not_before(pair.written_at, quiet_window),
        event_at=_utc(pair.written_at),
        task=KNOWLEDGE_REVIEW_TASK_PAIR,
        other_entry_fqn=pair.other_entry_fqn,
        other_entry_hash=pair.other_entry_hash,
        delivered=pair.delivered,
        pair_delivered=pair.pair_delivered,
    )


async def raise_pair_reviews(
    repo: Neo4jRepository,
    *,
    project_id: str,
    line: Mapping[str, Any],
    pairs: Sequence[PairSpec],
    quiet_window: timedelta = DEFAULT_QUIET_WINDOW,
    now: datetime | None = None,
) -> tuple[int, int, int]:
    """Raise a pair task for each pair on ``line`` (KC-2.19, R-KR-50) — ``(raised, already, obsoleted)``.

    The one place a pair request is spelled: it asks about the newer of the two entries whichever
    way round a caller gives them (`the_other_is_newer`), and the key holds both entries' texts, so
    the same pair in the same state is the same request (R-KR-05), and an edit of either asks again.
    Which pairs are similar enough to ask about is the caller's (KC-2.20).
    """
    if not pairs:
        return 0, 0, 0
    stamp = (now or datetime.now(UTC)).isoformat()
    return await _raise(repo, project_id, [_pair_request(pair, line, quiet_window) for pair in pairs], stamp)


# ---------------------------------------------------------------------------
# A new entry compared with its neighbours (KC-2.20, R-KR-01, R-KR-03)
# ---------------------------------------------------------------------------


async def _initialise_pair_scans(
    repo: Neo4jRepository, project_id: str, lines: Mapping[str, Mapping[str, Any]], stamp: str,
) -> int:
    """Mark the old base compared, once: the first pass that compares stamps every entry of every
    active line as compared at its text now, then records since when the project compares. A pass
    that dies midway records nothing, and the next one marks again — the marks are idempotent."""
    state_fqn = review_state_fqn(project_id)
    rows = await repo.query(PAIRS_SINCE_CYPHER, fqn=state_fqn)
    if not rows or rows[0]["pairs_since"]:
        return 0
    marked = 0
    chosen_by = {
        line_fqn: (await line_text_scope(repo, ReviewLine.of_branch(project_id, line))).params()
        for line_fqn, line in lines.items()
    }
    async with repo.write_transaction() as tx:
        for line_fqn in sorted(lines):
            after = ""
            while True:
                result = await tx.query(
                    INIT_PAIR_SCANS_CYPHER, line_fqn=line_fqn, after=after, page=PAIR_INIT_PAGE,
                    history=sorted(HISTORY_TYPES), now=stamp, uid="", **chosen_by[line_fqn],
                )
                count = int(result[0]["marked"] or 0) if result else 0
                marked += count
                if count < PAIR_INIT_PAGE:
                    break
                after = str(result[0]["last"])
        await tx.query(SET_PAIRS_SINCE_CYPHER, fqn=state_fqn, now=stamp)
    return marked


async def _pending_pairs_on_their_lines(
    repo: Neo4jRepository, project_id: str, rows: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """`PENDING_PAIRS_CYPHER`'s rows as their requests' lines read them (`claim_line_text.pending_pairs_on_lines`)."""
    named = sorted({str(r["line_fqn"]) for r in rows if r.get("entry_revised") or r.get("other_revised")})
    lines = {str(r["fqn"]): r for r in await repo.query(LINES_BY_FQN_CYPHER, line_fqns=named)} if named else {}
    return await claim_line_text.pending_pairs_on_lines(repo, project_id, rows, lines)


async def _reoriented_pairs(repo: Neo4jRepository, project_id: str, quiet_window: timedelta) -> list[RequestSpec]:
    """The pending pair tasks asked about the older of their two entries, asked about the newer.

    Raised by the sweep, each sets the request it turns aside (`RAISE_CYPHER`: the same pair either
    way round), keeping the person who asked for it (R-KR-53). The other entry is taken at its
    current text — the state a comparison would ask about now.

    What it does not do: turn a request about a text its entry no longer has. That entry was edited
    and is listed again (`TO_PAIR_CYPHER`), and that comparison asks about the pair.
    """
    rows = await _pending_pairs_on_their_lines(repo, project_id, await repo.query(
        PENDING_PAIRS_CYPHER, pid=project_id, pending=REQUEST_PENDING, pair=KNOWLEDGE_REVIEW_TASK_PAIR,
    ))
    specs = []
    for row in rows:
        pair = PairSpec(
            entry_fqn=str(row["entry_fqn"]), entry_hash=str(row["entry_hash"]),
            other_entry_fqn=str(row["other_entry_fqn"]), other_entry_hash=str(row["other_entry_hash"]),
            written_at=str(row["written_at"] or ""), other_written_at=str(row["other_written_at"] or ""),
        )
        if pair.newer_first() is not pair:
            line = {"fqn": row["line_fqn"], "incarnation": row["incarnation"]}
            specs.append(_pair_request(pair, line, quiet_window))
    return specs
