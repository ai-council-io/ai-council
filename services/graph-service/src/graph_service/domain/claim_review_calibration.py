"""The knowledge reviewer measured on the base's own answers (ADR-195, KC-2.6, R-KR-20, KC-2.19).

## What it does not do

- Measure where the base declares nothing. Replaced entries are the supersessions authors declared
  whose replaced side is still live and unchanged since; a project that has none is not measured
  at all — with no replacement answered the hit rate has no lower bound, the precision has none
  either, and the set would cost reviewer time for a number that could hold nothing.
- Know an unreplaced pair is unreplaced. The unreplaced pairs are the ones the contradiction judge
  acquitted with confidence before it was removed (KC-2.21), kept as `:KnowledgeReviewAcquittal`
  (`curation_retirement`), both bodies unchanged since. A reviewer that calls one of them a
  replacement is scored WRONG, even if it found a supersession nobody declared: the error lowers the
  measured precision and never raises it.
- Grow its negatives. Nothing adds to the acquittal pool any more, and an edit to either body
  removes a pair from it; when the pool runs dry a set has no unreplaced probe, its false-positive
  rate has no bound, and its precision reads «not measurable».
- Take an entry's word for it. An entry the base declares replaced is taken to be outdated at its
  line's code (KC-2.6); but «holds» is never read off the base's own entries any more. Measured twice,
  an entry «known to hold» was wrong from the moment it was written and a reviewer reading it right was
  scored wrong — 17 of 17 by code position (KC-2.29), 11 of 11 by «written with its code» (KC-2.30).
  Since KC-2.36 «holds» is a calibration fixture: an entry built from the code graph and checked in the
  checkout the reviewer reads (`claim_review_fixtures`). R-KR-51 judges only that share
  (`claim_review_queue.JUDGED_HOLDS_DRAWS`), and only while the set's control holds — the renamed
  declarations a reader of the statements marks.
- Measure the reviewer on prose. Fixtures state what the parser read — a signature, a class's
  methods; how the reviewer judges an entry about behaviour or design is not measured, and the share
  errs on the low side: «a second opinion is needed» is sound, «not needed» holds for statements the
  code proves.
- Know whether a pair of answers about one entry, with the diff and without it, saw the same code.
  The twin asks the plain probe's question; its answer should not depend on the diff whatever the
  entry's truth, so R-KR-08 counts the pairs split EITHER way (`diff_split_per_100`) and needs no known
  answer. A pair whose files changed on the line between its two answers is counted as split by the
  diff — the answers are not re-checked against one commit.
- Re-check a known answer when the probe is answered. «Holds» is read when the set is drawn; an
  entry's file that changes on its line before its probe is answered is scored against an answer
  that may no longer be true.
- Measure R-KR-10 on the base's entries. «More code than the entry says is not outdated» is measured
  on fixtures naming two of the methods of a class that declares more (`fixture_grown`); an entry whose
  files grew since it was written is no known answer (17 of 17 «wrong» marks right, KC-2.29).
- Ask again what was answered. A running set drawn before the code task was measured gets its code
  probes once (`ensure_calibrations`). A FINISHED set of an older form (`CALIBRATION_SHAPE`) is drawn
  again under the same reviewer, and only its fixtures are asked: every other probe it answered —
  pairs, twins, declared-replaced entries — is carried into the new set answered (`carried_from`),
  while the reviewer is the same and the entries' texts are the ones it read. Carried answers are as
  old as the set they came from; the set's date is the date its fixtures were answered.
- Measure other marks. «Disputes» is counted and shown; the precision is of «replaced» only.
- Gate anything. Marks apply on their own since KC-2.19; the measurement is reported, and the
  second opinion it is meant to switch on (R-KR-51) is a project's choice until KC-2.6.
- Run anything. The dispatch starts a run on its probes; the run reads blind (a signed token claim,
  `ai_council_shared.blind_reading`), so no read surface shows the reviewer the supersessions the set
  is built from.

## What it does

1. **Draw** (`build_calibration`): the set of one project as pair probes — the newer entry, the
   other one, the line it is reviewed on (the line of the newer entry's latest request, or for an
   entry review never asked about the live line it is anchored on, the default branch first), what
   a right answer names (`expected`) and the partner. Declared replacements first — the replacement
   asked about the entry it replaces should answer «replaces» — then the acquitted pairs, up to
   `CALIBRATION_MAX_PROBES`. The change share is taken when the set is drawn: declared supersessions
   over live entries, never below `NATURAL_CHANGE_SHARE`. Then the code probes (KC-2.6,
   `code_probes`): each declared-replaced entry bound to code, asked at its line's code no older than
   the declaration — a right answer marks it; up to `DIFF_TWINS_MAX` entries whose code has not moved
   since they were written and whose writer's commit is known, each asked twice — plainly, and with
   the diff of a change it already describes (R-KR-08, which needs no known answer); and the fixtures
   (`claim_review_fixtures.draw_fixtures`, KC-2.36) — a right answer marks a renamed declaration and
   nothing else.
2. **Run**: the queue leases, holds and records probes as it does requests (`claim_review_queue`
   with ``probes``) — the same tasks, the same second opinion, the same grounds check. The dispatch
   takes a set's probes only while the project's reviewer names its prompt (`measurable_now`): a
   measurement of an unnamed reviewer could never count, so its probes wait, and the panel says why.
   A set waits for the project's daily budget like its live requests, unless a person asked for it
   (`request_calibration`, R-KR-53): then its probes go past a spent budget and do not count.
3. **Score** (`settle_calibrations`): each requirement is read as soon as its own probes are closed
   — R-KR-51's fixtures and their control, R-KR-10's «grown» fixtures, R-KR-08's twins, R-KR-20's
   pairs — and written on the running set (KR-18). When no probe of a calibration is waiting, its
   answers are read against what each probe expected and the calibration is closed with its numbers — for the
   code task, the marks per hundred fixtures that hold and whether that asks for a second opinion
   (R-KR-51), the marks per hundred «grown» fixtures (R-KR-10), and the control both are judged under;
   with a diff, the twins split either way per hundred pairs (R-KR-08, `judges_the_diff`). A fixture
   closed because its facts did not hold at the checkout is counted apart and scored nothing.
   A closed set scored by an older form is scored again from its own probes (`rescore_calibrations`,
   `SCORE_FORM`) — only while they still give the answers it closed with. A probe
   drawn before KC-2.19 — one entry, asked the withdrawn open question — is closed with its cause
   first, so its calibration closes with what was answered.
4. **Stand** (`attach_calibrations`): each project's latest measurement beside the reviewer that
   answers its queue now — the model of the first pass and the prompt's fingerprint, as the worker
   reported them. A measurement counts only for the reviewer it was made with.
5. **Keep** (`ensure_calibrations`, hourly with the claim-review sweep): a project whose live
   reviewer has no measurement gets one drawn; one with nothing to measure says why, once; one whose
   measurement is of an older form gets its fixtures drawn and the rest carried (KC-2.36).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.calibration_fixture import UNMET_CAUSE
from ai_council_shared.graph_labels import base_entity_mark
from ai_council_shared.knowledge_review import (
    MARK_CODE_DIVERGES,
    MARK_OUTDATED,
    MARK_SUPERSEDED_BY,
    MARK_SUPERSEDES,
    code_predates_claim,
    knowledge_review_prompt_parts,
    marks_of,
    replacement_action,
    replacement_actions,
    reviewer_model,
)

from graph_service.domain import claim_line_text, claim_review_probe_lines
from graph_service.domain.claim_review_fixtures import draw_fixtures, fixture_rows
from graph_service.domain.claim_review_queue import (
    CALIBRATION_DONE,
    CALIBRATION_NO_SET,
    CALIBRATION_RUNNING,
    CODE_HOLDS_DERIVED_FROM_CODE,
    CODE_MEASURABLE_AT,
    CONTROL_MEASURABLE_AT,
    FIXTURE_LABEL,
    FIXTURE_PROBE_KINDS,
    HEALTH_WINDOW,
    HOLDS_PROBE_KINDS,
    NATURAL_CHANGE_SHARE,
    PRECISION_CONFIDENCE,
    PROBE_CODE_HOLDS,
    PROBE_CODE_HOLDS_WITH_DIFF,
    PROBE_FIXTURE_GROWN,
    PROBE_FIXTURE_HOLDS,
    PROBE_FIXTURE_OUTDATED,
    PROBE_LABEL,
    CalibrationStanding,
    ProjectReviewHealth,
    diff_split_per_100,
    lower_bound,
    precision_lower_bound,
    upper_bound,
    wrong_marks_per_100,
)
from graph_service.domain.claim_reviews import (
    CAUSE_OPEN_FORM_PROBE,
    HISTORY_TYPES,
    REASON_CODE_CHANGED,
    REASON_OLD_BASE,
    REASON_SIMILAR_ENTRY,
    REQUEST_ANSWERED,
    REQUEST_LEASED,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    dismissed_on_line,
    line_checkout,
    open_form_probe,
    reviewable,
    the_other_is_newer,
)
from graph_service.domain.claims import fine_bound, fingerprints_on_line, whole_part_bound
from graph_service.domain.supersessions import DECLARED_SOURCE
from graph_service.domain.uncommitted import (
    STATE_LANDED,
    STATE_READ,
    awaits_its_work,
    unchanged_since_written,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

CALIBRATION_LABEL = "KnowledgeReviewCalibration"
#: A pair the contradiction judge acquitted with confidence before it was removed — the set's
#: negatives, written once by `curation_retirement` and by nothing since.
ACQUITTAL_LABEL = "KnowledgeReviewAcquittal"

#: What a probe is, by what the base knows of its pair (KC-2.19: a probe is a pair task).
PROBE_REPLACED = "replaced"
PROBE_UNREPLACED_JUDGED = "unreplaced_judged"
#: A code task in the old base's form (KC-2.6): an entry asked whether it holds at its line's code.
#: Declared replaced — a right answer marks it; known to hold (`PROBE_CODE_HOLDS`, and its twin asked
#: with a diff, `PROBE_CODE_HOLDS_WITH_DIFF` — both defined where the queue reads them) — none does.
PROBE_CODE_OUTDATED = "code_outdated"
PROBE_KINDS = (
    PROBE_REPLACED, PROBE_UNREPLACED_JUDGED, PROBE_CODE_OUTDATED, *HOLDS_PROBE_KINDS, *FIXTURE_PROBE_KINDS,
)
CODE_PROBE_KINDS = frozenset({PROBE_CODE_OUTDATED, *HOLDS_PROBE_KINDS, *FIXTURE_PROBE_KINDS})
#: The marks a code verdict sets (`knowledge_review.marks_of`) — what a code probe is scored by.
CODE_MARKS = frozenset({MARK_OUTDATED, MARK_CODE_DIVERGES})


@dataclass(frozen=True)
class Requirement:
    """One requirement a set answers, and the probes that decide it (KR-18).

    A set is judged requirement by requirement: the moment every probe of one requirement is closed —
    answered, or closed unasked — its numbers are read and written on the running set, while the rest
    of the set goes on being asked. A requirement with no probes in a set is not judged there, and
    ``fields`` is what the requirement decides: a partial write names only these, so it cannot blank
    the numbers another requirement already wrote.
    """

    name: str
    kinds: frozenset[str]
    fields: tuple[str, ...]


#: R-KR-20 — the base's own declared and acquitted pairs, and the precision of «replaced».
REQUIREMENT_PAIRS = "pairs"
#: R-KR-51 — declarations the code proves (and the renamed control that says the reviewer reads
#: them): the wrong marks per hundred.
REQUIREMENT_FIXTURES = "fixtures"
#: R-KR-10 — declarations naming part of a class's methods: more code is not outdated.
REQUIREMENT_GROWN = "grown"
#: R-KR-08 — the twins: one entry asked with a diff and without it (R-KR-08).
REQUIREMENT_TWINS = "twins"
#: The code task in its older form — entries the base declares replaced, bound to code.
REQUIREMENT_CODE = "code"

CALIBRATION_REQUIREMENTS: Final = (
    Requirement(REQUIREMENT_PAIRS, frozenset({PROBE_REPLACED, PROBE_UNREPLACED_JUDGED}), (
        "replaced", "named", "named_other", "unreplaced", "claimed", "claimed_partner",
        "other_hiding", "tpr_lower", "fpr_upper", "precision_lower",
    )),
    Requirement(REQUIREMENT_FIXTURES, frozenset({PROBE_FIXTURE_HOLDS, PROBE_FIXTURE_OUTDATED}), (
        "fixture_holds", "fixture_wrong", "fixture_outdated", "fixture_outdated_marked",
    )),
    Requirement(REQUIREMENT_GROWN, frozenset({PROBE_FIXTURE_GROWN}), (
        "fixture_grown", "fixture_grown_marked",
    )),
    Requirement(REQUIREMENT_TWINS, frozenset({PROBE_CODE_HOLDS, PROBE_CODE_HOLDS_WITH_DIFF}), (
        "code_holds", "code_wrong", "code_holds_with_diff", "code_wrong_with_diff",
        "diff_pairs", "diff_pairs_split", "diff_pairs_hidden", "diff_unshown",
    )),
    Requirement(REQUIREMENT_CODE, frozenset({PROBE_CODE_OUTDATED}), (
        "code_outdated", "code_marked",
    )),
)
#: Entries whose code has not moved since they were written asked twice — plainly, and with the diff
#: of a change they describe (R-KR-08) — at most: the first drawn whose writer's commit is known. Sixty
#: pairs pass `CODE_MEASURABLE_AT` with room for the ones the run can stage no diff for. Until KC-2.36
#: 150 were asked plainly for R-KR-51; their known answer was refuted, so a plain one without a twin
#: measures nothing and is no longer drawn.
DIFF_TWINS_MAX = 60
CODE_HOLDS_MAX = DIFF_TWINS_MAX
CODE_HOLDS_SCAN = 4 * CODE_HOLDS_MAX
#: Fixtures of each judged kind a draw must find before a set of an older form is drawn again: what
#: the rule needs answered (`CODE_MEASURABLE_AT`) and five to spare for the ones the checkout closes.
CODE_HOLDS_TO_DRAW = CODE_MEASURABLE_AT + 5
#: Renamed declarations a draw must find likewise — the control's measurable count and five to spare.
CONTROL_TO_DRAW = CONTROL_MEASURABLE_AT + 5
#: The form of the instrument a set is drawn with, kept on the set. A finished set of another form is
#: drawn again under the same reviewer once the base can measure this one (`ensure_calibrations`).
#: Moved whenever what a set measures, or how its known answers are drawn, changes:
#:   2026-10-14 — entries known to hold drawn whatever the live review said of them, and asked a
#:                second time with a diff of a change they describe (KC-2.30).
#: NOT moved 2026-10-15, when a pair probe began to ask about the newer of its two entries as a live
#: pair task does (`claim_reviews.the_other_is_newer`). On the closed ai_council set of the form above
#: the reviewer was told «newer entry» of the older one in 65 of 133 answered acquitted pairs, and
#: called the pair a replacement 4 times in those 65 against 4 in the 68 told rightly — nothing a new
#: set could tell apart, at ~280 tasks of the project's daily budget. The next set is drawn this way.
#:   2026-10-16 — «holds» from calibration fixtures (KC-2.36); the rest of a finished set of the same
#:                reviewer is carried, not asked again, so moving the form costs the fixtures only.
CALIBRATION_SHAPE = "2026-10-16"

#: The form of the SCORE kept on a closed set — what its answers are read for, not how it was drawn.
#: A closed set scored by an older form is scored again from its own probes by the sweep
#: (`rescore_calibrations`): the answers are the same, only what is counted from them moved.
#:   2026-10-15 — the twins split both ways, `diff_pairs_hidden` (R-KR-08).
#:   2026-10-26 — each requirement is judged as soon as its own probes are closed (KR-18): a running
#:                set carries the numbers of the requirements already judged, and a closed set says
#:                which ones it judged (`judged_requirements`).
SCORE_FORM = "2026-10-26"

#: Probes one calibration holds at most — reviewer time is the cost (one slot answers ~40 an hour,
#: KC-2.0), so a set past this would hold the slot for more than a day.
CALIBRATION_MAX_PROBES = 1000

NO_SET_REASON = (
    "the base declares no supersession whose replaced entry is still live and unchanged, so there "
    "is nothing the reviewer's «replaced» can be checked against"
)
#: A set needs a line to review each probe on: its entry's latest request's, or the live line the
#: entry is anchored on.
NO_LINE_REASON = (
    "no entry the base declares replaced is raised for review or anchored on a live line, so none "
    "has a line its probe could be reviewed on"
)

#: The set measures the reviewer on the entries it reviews — the one rule (`claim_reviews.reviewable`).
_REVIEWABLE_K = reviewable("k")
_REVIEWABLE_N = reviewable("n")

REPLACED_CYPHER = f"""
// knowledge-review-calibration:replaced
MATCH (a:KnowledgeEntry {{project_id: $pid}})-[c:CONTRADICTS]->(b:KnowledgeEntry)
WHERE c.source = $declared AND coalesce(c.stale_fqn, '') <> ''
WITH c, CASE WHEN c.stale_fqn = a.fqn THEN a ELSE b END AS k,
        CASE WHEN c.stale_fqn = a.fqn THEN b ELSE a END AS n
WHERE {_REVIEWABLE_K} AND {_REVIEWABLE_N}
  AND (CASE WHEN c.fqn_a = k.fqn THEN c.hash_a ELSE c.hash_b END) = k.content_hash
RETURN k.fqn AS stale, coalesce(k.content_hash, '') AS stale_hash, toString(k.updated_at) AS stale_written_at,
       n.fqn AS replacement, coalesce(n.content_hash, '') AS replacement_hash,
       toString(n.updated_at) AS replacement_written_at,
       k.revision_seq IS NOT NULL AS stale_revised, n.revision_seq IS NOT NULL AS replacement_revised
ORDER BY stale, replacement
"""

#: Entries live and reviewable, and declarations — the change share's two numbers.
CHANGE_SHARE_CYPHER = f"""
// knowledge-review-calibration:change-share
MATCH (k:KnowledgeEntry {{project_id: $pid}})
WHERE {_REVIEWABLE_K}
WITH count(k) AS live
OPTIONAL MATCH (:KnowledgeEntry {{project_id: $pid}})-[c:CONTRADICTS]->(:KnowledgeEntry)
WHERE c.source = $declared
RETURN live, count(c) AS declared
"""

JUDGED_CYPHER = f"""
// knowledge-review-calibration:judged
MATCH (v:{ACQUITTAL_LABEL} {{project_id: $pid}})
MATCH (k:KnowledgeEntry {{fqn: v.fqn_a}})
MATCH (n:KnowledgeEntry {{fqn: v.fqn_b}})
WHERE {_REVIEWABLE_K} AND {_REVIEWABLE_N}
  AND NOT (k)-[:CONTRADICTS]-() AND NOT (n)-[:CONTRADICTS]-()
RETURN k.fqn AS a, coalesce(k.content_hash, '') AS hash_a, toString(k.updated_at) AS written_a,
       n.fqn AS b, coalesce(n.content_hash, '') AS hash_b, toString(n.updated_at) AS written_b,
       coalesce(v.content_signature, '') AS signature,
       k.revision_seq IS NOT NULL AS revised_a, n.revision_seq IS NOT NULL AS revised_b
ORDER BY a, b
"""

#: The line each entry is reviewed on: that of its latest request — or, for an entry review has not
#: asked about yet (the old base, KC-3.1), the live line it is anchored on, the default branch first:
#: the line the sweep would ask about it on (`claim_reviews.UNCHECKED_CYPHER`).
LINES_CYPHER = """
// knowledge-review-calibration:lines
UNWIND $entries AS entry
OPTIONAL MATCH (r:ClaimReviewRequest {project_id: $pid, entry_fqn: entry})
WITH entry, r ORDER BY r.raised_at DESC
WITH entry, collect(r)[0] AS latest
OPTIONAL MATCH (k:KnowledgeEntry {fqn: entry})-[anchor:ANCHORED_IN]->(line:Branch)
WHERE anchor.anchor_state = 'anchored' AND coalesce(anchor.incarnation, '1') = coalesce(line.incarnation, '1')
  AND line.status = $active
WITH entry, latest, line
ORDER BY toLower(toString(coalesce(line.is_default, false))) = 'true' DESC, line.fqn
WITH entry, latest, collect(line)[0] AS anchored
RETURN entry,
       CASE WHEN latest IS NOT NULL THEN latest.line_fqn ELSE anchored.fqn END AS line_fqn,
       CASE WHEN latest IS NOT NULL THEN coalesce(latest.incarnation, '1')
            ELSE coalesce(anchored.incarnation, '1') END AS incarnation
"""

BUILD_CYPHER = f"""
// knowledge-review-calibration:build
CREATE (cal:{CALIBRATION_LABEL} {{
    fqn: $fqn, project_id: $pid, state: $running, created_at: $now, change_share: $change_share,
    live_entries: $live, declared: $declared, probes: size($probes), drawn_replaced: $replaced,
    drawn_judged: $judged, drawn_code_outdated: $code_outdated, drawn_code_holds: $code_holds,
    drawn_code_holds_with_diff: $with_diff, code_holds_drawn: $code_holds_drawn, shape: $shape,
    drawn_fixtures: $fixtures_drawn, carried: $carried, carried_from: $carried_from,
    prompt_parts: $prompt_parts, judged_requirements: [], requirement_judged_at: $judged_at
}})
SET cal:Entity
{base_entity_mark("cal")}
WITH cal
UNWIND $probes AS probe
CREATE (p:{PROBE_LABEL} {{
    fqn: probe.fqn, project_id: $pid, calibration_fqn: $fqn, entry_fqn: probe.entry,
    entry_hash: probe.entry_hash, other_entry_fqn: probe.other, task: probe.task,
    line_fqn: probe.line_fqn, incarnation: probe.incarnation,
    kind: probe.kind, expected: probe.expected, partners: probe.partners, reasons: probe.reasons,
    diff_before: probe.diff_before,
    status: $pending, attempts: 0, raised_at: $now, event_at: $now, not_before: $now
}})
SET p:Entity
{base_entity_mark("p")}
RETURN count(p) AS written
"""

#: The code probes added to a running calibration drawn before the code task was measured (KC-2.6):
#: once — the counts it is drawn with say it was done, even when there was nothing to add.
ADD_CODE_PROBES_CYPHER = f"""
// knowledge-review-calibration:add-code-probes
MATCH (cal:{CALIBRATION_LABEL} {{fqn: $fqn}})
WHERE cal.state = $running AND cal.drawn_code_holds IS NULL
SET cal.probes = coalesce(cal.probes, 0) + size($probes), cal.drawn_code_outdated = $code_outdated,
    cal.drawn_code_holds = $code_holds, cal.drawn_code_holds_with_diff = $with_diff,
    cal.code_holds_drawn = $code_holds_drawn, cal.drawn_fixtures = $fixtures_drawn
WITH cal
UNWIND $probes AS probe
CREATE (p:{PROBE_LABEL} {{
    fqn: probe.fqn, project_id: cal.project_id, calibration_fqn: cal.fqn, entry_fqn: probe.entry,
    entry_hash: probe.entry_hash, other_entry_fqn: probe.other, task: probe.task,
    line_fqn: probe.line_fqn, incarnation: probe.incarnation,
    kind: probe.kind, expected: probe.expected, partners: probe.partners, reasons: probe.reasons,
    diff_before: probe.diff_before,
    status: $pending, attempts: 0, raised_at: $now, event_at: $now, not_before: $now
}})
SET p:Entity
{base_entity_mark("p")}
RETURN count(p) AS written
"""

#: The calibration fixtures a set's probes ask about (KC-2.36), written in the transaction that writes
#: the probes — a probe never stands without its fixture.
FIXTURES_WRITE_CYPHER = f"""
// knowledge-review-calibration:fixtures
UNWIND $fixtures AS f
MERGE (x:{FIXTURE_LABEL} {{fqn: f.fqn}})
SET x += f
SET x:Entity
{base_entity_mark("x")}
RETURN count(x) AS written
"""

#: What a finished set of the same reviewer answered that a new set can carry instead of asking again
#: (KC-2.36): every answered probe but a fixture, whose entry — and a pair's other entry — still holds
#: the text it was answered about and is one review covers.
CARRIED_CYPHER = f"""
// knowledge-review-calibration:carried
MATCH (old:{PROBE_LABEL} {{calibration_fqn: $src}})
WHERE old.status = $answered AND old.task IS NOT NULL AND NOT coalesce(old.kind, '') IN $fixture_kinds
MATCH (k:KnowledgeEntry {{fqn: old.entry_fqn}})
WHERE (k.content_hash = old.entry_hash OR k.revision_seq IS NOT NULL) AND {_REVIEWABLE_K}
OPTIONAL MATCH (n:KnowledgeEntry {{fqn: old.other_entry_fqn}})
WITH old, k, n
WHERE coalesce(old.other_entry_fqn, '') = ''
   OR (n IS NOT NULL AND (n.content_hash = coalesce(old.other_reviewed_hash, '') OR n.revision_seq IS NOT NULL)
       AND {_REVIEWABLE_N})
RETURN old.fqn AS fqn, old.kind AS kind, coalesce(old.answered_by_part, []) AS parts,
       coalesce(old.first_answered_by, old.answered_by, []) AS by, coalesce(old.line_fqn, '') AS line_fqn,
       old.entry_fqn AS entry, old.entry_hash AS entry_hash, k.revision_seq IS NOT NULL AS entry_revised,
       coalesce(old.other_entry_fqn, '') AS other, coalesce(old.other_reviewed_hash, '') AS other_hash,
       coalesce(n.revision_seq IS NOT NULL, false) AS other_revised
ORDER BY fqn
"""

#: The carried probes written into the new set, each a copy of the answered one naming where it came from.
#: Nothing of the old set's take travels: a carried answer was handed to no reviewer in this set, and a
#: copied `taken_at` would spend the day's budget again (`claim_review_queue.SPENT_CYPHER`).
CARRY_WRITE_CYPHER = f"""
// knowledge-review-calibration:carry
UNWIND $rows AS row
MATCH (old:{PROBE_LABEL} {{fqn: row.from}})
CREATE (p:{PROBE_LABEL})
SET p = properties(old)
REMOVE p.taken_at, p.lease_run, p.lease_until
SET p.fqn = row.fqn, p.calibration_fqn = $fqn, p.carried_from = old.fqn, p:Entity
{base_entity_mark("p")}
WITH count(p) AS written
MATCH (cal:{CALIBRATION_LABEL} {{fqn: $fqn}})
SET cal.probes = coalesce(cal.probes, 0) + written
RETURN written
"""

#: Running calibrations drawn before the code task was measured — they get their code probes once.
WITHOUT_CODE_PROBES_CYPHER = f"""
// knowledge-review-calibration:without-code-probes
MATCH (cal:{CALIBRATION_LABEL})
WHERE cal.state = $running AND cal.drawn_code_holds IS NULL
RETURN cal.fqn AS fqn, cal.project_id AS project_id
"""

#: Review checks these against code (`claim_reviews._CODE_CHECKED`): reviewable, and not waiting for
#: work its writer had not committed yet (R-KR-54).
_CODE_CHECKED_K = f"({_REVIEWABLE_K} AND NOT {awaits_its_work('k')})"

#: Every entry the base declares replaced — none of them is asked whether it holds.
DECLARED_STALE_CYPHER = """
// knowledge-review-calibration:declared-stale
MATCH (a:KnowledgeEntry {project_id: $pid})-[c:CONTRADICTS]->(:KnowledgeEntry)
WHERE c.source = $declared AND coalesce(c.stale_fqn, '') <> ''
RETURN collect(DISTINCT c.stale_fqn) AS stale
"""

#: The replaced side of each declaration the review checks against code, unchanged since it was
#: declared, bound to code: an entry its author said is no longer true. When it was declared — the
#: line's code has to be at least as new for the answer to be known.
CODE_OUTDATED_CYPHER = f"""
// knowledge-review-calibration:code-outdated
MATCH (a:KnowledgeEntry {{project_id: $pid}})-[c:CONTRADICTS]->(b:KnowledgeEntry)
WHERE c.source = $declared AND coalesce(c.stale_fqn, '') <> ''
WITH c, CASE WHEN c.stale_fqn = a.fqn THEN a ELSE b END AS k
WHERE {_CODE_CHECKED_K} AND NOT coalesce(k.type, '') IN $history
  AND (CASE WHEN c.fqn_a = k.fqn THEN c.hash_a ELSE c.hash_b END) = k.content_hash
  AND EXISTS {{ MATCH (k)-[:DOCUMENTS]->(d) WHERE {fine_bound("d")} OR {whole_part_bound("d")} }}
WITH k, max(toString(c.since)) AS since
RETURN k.fqn AS entry, coalesce(k.content_hash, '') AS entry_hash, since, k.revision_seq IS NOT NULL AS revised
ORDER BY entry
"""

#: Each asked entry on the line it would be asked on: set aside there by review (R-KR-49 — the queue
#: would close its probe), and the line, whose commit time says whether its code is new enough.
CODE_LINES_CYPHER = f"""
// knowledge-review-calibration:code-lines
UNWIND $rows AS row
MATCH (k:KnowledgeEntry {{fqn: row.entry}})
MATCH (on_line:Branch {{fqn: row.line}})
RETURN row.entry AS entry, {dismissed_on_line("k", "on_line")} AS dismissed, properties(on_line) AS line
"""

#: Entries with a position on a live line for the text they hold now, naming code — the replacements
#: first, then the latest written — written with the hook that kept every file they are about as they
#: saw it (`written_against`, KC-2.29). Whether that code is still the line's is the caller's to read.
#: Taken whatever the live review said of them (KC-2.30): a known answer comes from what the entry was
#: written against, and an entry the reviewer marked is the wrong mark the share counts — keeping only
#: the positions no verdict touched, and none review set aside, drew the entries it had already
#: agreed with, and the pool emptied the day the live queue reached them.
#: It starts from the project's entries, by the `(project_id, content_hash)` index the product builds
#: (KR-34): named on the entry, the project left the planner free to start from the other end — every
#: branch of the installation and every position on it, the project filtered last: 211 871 store accesses
#: a draw for 240 rows on the stand (2026-11-09), against 29 615 from the entries. `content_hash IS NOT
#: NULL` lets the seek use the index and changes no answer: the position must match the entry's hash.
CODE_HOLDS_CYPHER = f"""
// knowledge-review-calibration:code-holds
MATCH (k:KnowledgeEntry {{project_id: $pid}})
USING INDEX SEEK k:KnowledgeEntry(project_id, content_hash)
WHERE k.content_hash IS NOT NULL
MATCH (k)-[:HAS_CLAIM]->(c:KnowledgeClaim)-[on:CLAIMED_ON]->(on_line:Branch)
WHERE on_line.status = $active AND coalesce(on.incarnation, '1') = coalesce(on_line.incarnation, '1')
  AND coalesce(c.archived_at, '') = ''
  AND coalesce(c.verified_fingerprints, '{{}}') <> '{{}}' AND c.entry_hash = k.content_hash
  AND {_CODE_CHECKED_K} AND NOT coalesce(k.type, '') IN $history AND NOT k.fqn IN $exclude
  AND coalesce(k.uncommitted_state, '') IN $tree_read AND coalesce(k.written_against, '{{}}') <> '{{}}'
RETURN k.fqn AS entry, coalesce(k.content_hash, '') AS entry_hash, on_line.fqn AS line_fqn,
       coalesce(on_line.incarnation, '1') AS incarnation, on_line.repo_id AS repo_id, on_line.name AS branch,
       c.verified_fingerprints AS prints, k.written_against AS against,
       coalesce(k.uncommitted_over, '') AS over, k.revision_seq IS NOT NULL AS revised
ORDER BY k.fqn IN $prefer DESC, toString(k.updated_at) DESC, k.fqn
LIMIT $scan
"""


def code_holds_params(project_id: str, *, exclude: Sequence[str], prefer: Collection[str]) -> dict[str, Any]:
    """What `CODE_HOLDS_CYPHER` is asked with for ``project_id``: ``exclude`` — the entries a declaration
    calls stale, ``prefer`` — their replacements, read first. One spelling, so a gate that plans the
    statement asks exactly what `code_probes` asks (KR-34)."""
    return {
        "pid": project_id, "active": BRANCH_STATUS_ACTIVE, "history": sorted(HISTORY_TYPES),
        "exclude": list(exclude), "prefer": sorted(prefer), "scan": CODE_HOLDS_SCAN, "uid": "",
        "tree_read": [STATE_READ, STATE_LANDED],
    }


#: The one record that a project has nothing to measure — refreshed, never stacked.
NO_SET_CYPHER = f"""
// knowledge-review-calibration:no-set
MERGE (cal:{CALIBRATION_LABEL} {{fqn: $fqn}})
ON CREATE SET cal.created_at = $now
SET cal.project_id = $pid, cal.state = $no_set, cal.reason = $reason, cal.checked_at = $now,
    cal.drawn_judged = $judged
SET cal:Entity
{base_entity_mark("cal")}
"""

RUNNING_CYPHER = f"""
// knowledge-review-calibration:running
MATCH (cal:{CALIBRATION_LABEL})
WHERE cal.state = $running
RETURN cal.fqn AS fqn
"""

OPEN_PROBES_CYPHER = f"""
// knowledge-review-calibration:open
UNWIND $fqns AS f
MATCH (cal:{CALIBRATION_LABEL} {{fqn: f}})
WHERE cal.state = $running
OPTIONAL MATCH (p:{PROBE_LABEL} {{calibration_fqn: cal.fqn}})
WHERE p.status IN [$pending, $leased]
RETURN cal.fqn AS fqn, count(p) AS open, coalesce(cal.change_share, $natural) AS change_share,
       coalesce(cal.judged_requirements, []) AS judged,
       coalesce(cal.requirement_judged_at, $empty) AS judged_at
"""

PROBES_CYPHER = f"""
// knowledge-review-calibration:probes
MATCH (p:{PROBE_LABEL} {{calibration_fqn: $fqn}})
RETURN p.kind AS kind, p.status AS status, coalesce(p.expected, []) AS expected,
       coalesce(p.partners, []) AS partners, coalesce(p.answer, '') AS answer,
       coalesce(p.first_answered_by, p.answered_by, []) AS first_answered_by,
       coalesce(p.prompt_identity, '') AS prompt_identity, p.entry_fqn AS entry,
       coalesce(p.diff_shown, false) AS diff_shown, coalesce(p.cause, '') AS cause
"""

#: What the sweep last found to draw the next set from, kept on the measurement it would replace.
HOLDS_POOL_CYPHER = f"""
// knowledge-review-calibration:holds-pool
MATCH (cal:{CALIBRATION_LABEL} {{fqn: $fqn}})
SET cal.holds_pool = $holds, cal.holds_pool_at = $now
"""

CLOSE_CALIBRATION_CYPHER = f"""
// knowledge-review-calibration:close
MATCH (cal:{CALIBRATION_LABEL} {{fqn: $fqn}})
WHERE cal.state = $running
SET cal += $result, cal.state = $done, cal.finished_at = $now
RETURN cal.fqn AS fqn
"""

#: The numbers of ONE requirement, written while the set still runs (KR-18): only that requirement's
#: fields, so a later pass cannot blank what an earlier one wrote. `judged_requirements` is the record
#: that this requirement is done — a set is judged once per requirement, not once per sweep.
SETTLE_REQUIREMENT_CYPHER = f"""
// knowledge-review-calibration:settle-requirement
MATCH (cal:{CALIBRATION_LABEL} {{fqn: $fqn}})
WHERE cal.state = $running
SET cal += $result, cal.judged_requirements = $judged, cal.requirement_judged_at = $judged_at
RETURN cal.fqn AS fqn
"""

#: Every probe of a set as it stands, for a new set that reuses its questions instead of drawing new
#: ones (KR-18): only a prompt part moved, so the probes are the same — their answers are what the
#: changed part may have affected.
OLD_PROBES_CYPHER = f"""
// knowledge-review-calibration:old-probes
MATCH (p:{PROBE_LABEL} {{calibration_fqn: $fqn}})
RETURN properties(p) AS probe
ORDER BY p.fqn
"""

#: A calibration fixture's text at its address, by content hash — what a fixture probe's answer was
#: read against. Fixtures are not `KnowledgeEntry`, so `CARRIED_CYPHER` cannot vouch for them; a new
#: set carrying their answers asks this instead (KR-18).
FIXTURE_HASHES_CYPHER = f"""
// knowledge-review-calibration:fixture-hashes
UNWIND $fqns AS f
MATCH (x:{FIXTURE_LABEL} {{fqn: f}})
RETURN x.fqn AS fqn, coalesce(x.content_hash, '') AS hash
"""

#: The answer of an old probe written into the probe of the new set that already carries its question
#: (KR-18): a copy of every answer field, and nothing of the old set's take — a copied `taken_at`
#: would spend the day's budget again (`claim_review_queue.SPENT_CYPHER`).
CARRY_ANSWER_CYPHER = f"""
// knowledge-review-calibration:carry-answer
UNWIND $rows AS row
MATCH (old:{PROBE_LABEL} {{fqn: row.from}})
MATCH (p:{PROBE_LABEL} {{fqn: row.fqn}})
SET p = properties(old)
REMOVE p.taken_at, p.lease_run, p.lease_until
SET p.fqn = row.fqn, p.calibration_fqn = $fqn, p.carried_from = old.fqn,
    p.prompt_identity = $prompt, p:Entity
RETURN count(p) AS written
"""

#: Closed sets scored by an older form, with what their score was read from.
SCORED_BEFORE_CYPHER = f"""
// knowledge-review-calibration:scored-before
MATCH (cal:{CALIBRATION_LABEL})
WHERE cal.state = $done AND coalesce(cal.scored_form, '') <> $form
RETURN cal.fqn AS fqn, coalesce(cal.change_share, $natural) AS change_share,
       coalesce(cal.answered, 0) AS answered
"""

#: A closed set's score written again — only while its probes still say what they said when it was
#: closed (the same number answered); otherwise the score it closed with stands.
RESCORE_CYPHER = f"""
// knowledge-review-calibration:rescore
MATCH (cal:{CALIBRATION_LABEL} {{fqn: $fqn}})
WHERE cal.state = $done AND coalesce(cal.answered, 0) = $answered
SET cal += $result
RETURN cal.fqn AS fqn
"""

STANDINGS_CYPHER = f"""
// knowledge-review-calibration:standings
MATCH (cal:{CALIBRATION_LABEL})
OPTIONAL MATCH (p:{PROBE_LABEL} {{calibration_fqn: cal.fqn}})
WITH cal, count(p) AS probes,
     sum(CASE WHEN p.status = $answered THEN 1 ELSE 0 END) AS answered
RETURN cal {{.*}} AS cal, probes, answered
"""

#: The reviewer answering each project's live queue now: who gave the first pass of its latest
#: answer, and with which prompt. Answers written before the fields read as the standing pass's.
LIVE_REVIEWER_CYPHER = """
// knowledge-review-calibration:live-reviewer
MATCH (r:ClaimReviewRequest)
WHERE r.status = $answered AND r.answered_at >= $since
WITH r.project_id AS project_id, r ORDER BY r.answered_at DESC
WITH project_id, collect(r)[0] AS latest
RETURN project_id, coalesce(latest.prompt_identity, '') AS prompt_identity,
       coalesce(latest.first_answered_by, latest.answered_by, []) AS first_answered_by
"""

#: A project's finished measurements, newest first — each reviewer's latest is kept by the reader.
PROJECT_CALIBRATIONS_CYPHER = f"""
// knowledge-review-calibration:of-project
MATCH (cal:{CALIBRATION_LABEL})
WHERE cal.project_id = $pid AND cal.state = $done
RETURN properties(cal) AS cal
ORDER BY cal.finished_at DESC
"""

#: Probes drawn before KC-2.19 that still wait — closed with their cause, so the calibration that
#: holds them closes with what was answered and no run asks them in a form the reviewer is no longer
#: given.
CLOSE_OPEN_FORM_PROBES_CYPHER = f"""
// knowledge-review-calibration:close-open-form
MATCH (r:{PROBE_LABEL})
WHERE r.status IN [$pending, $leased] AND {open_form_probe("r")}
SET r.status = $obsolete, r.cause = $cause, r.obsoleted_at = $now
REMOVE r.lease_run, r.lease_until, r.waiting_for
RETURN count(r) AS closed
"""

DUE_PROBES_CYPHER = f"""
// knowledge-review-calibration:due
MATCH (p:{PROBE_LABEL})
WHERE p.status IN [$pending, $leased]
  AND (p.status = $pending OR (p.status = $leased AND p.lease_until < $now))
  AND p.not_before <= $now AND p.project_id IN $measurable
RETURN p.project_id AS project_id, p.calibration_fqn AS calibration_fqn, count(p) AS due,
       count(p.requested_at) AS requested
ORDER BY project_id
LIMIT $limit
"""

#: A person asks for the project's running set to be answered now (`request_calibration`): its probes
#: still waiting are marked, the first asker and time staying. The set keeps them too, so a probe added
#: to it later (`add_code_probes`) is marked by the next ask with the first one's time.
REQUEST_CALIBRATION_CYPHER = f"""
// knowledge-review-calibration:request
MATCH (cal:{CALIBRATION_LABEL})
WHERE cal.project_id = $pid AND cal.state = $running
WITH cal ORDER BY cal.created_at DESC LIMIT 1
SET cal.requested_at = coalesce(cal.requested_at, $now), cal.requested_by = coalesce(cal.requested_by, $by)
WITH cal
CALL (cal) {{
  MATCH (p:{PROBE_LABEL} {{calibration_fqn: cal.fqn}})
  WHERE p.status IN [$pending, $leased]
  SET p.requested_at = coalesce(p.requested_at, cal.requested_at),
      p.requested_by = coalesce(p.requested_by, cal.requested_by)
  RETURN count(p) AS probes
}}
RETURN cal.fqn AS fqn, probes, cal.requested_at AS requested_at, cal.requested_by AS requested_by
"""


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def calibration_of_probe(probe_fqn: str) -> str:
    """The calibration a probe belongs to, read off its address."""
    project, _, path = probe_fqn.partition("::claim-review-probe/")
    return f"{project}::knowledge-review-calibration/{path.split('/', 1)[0]}" if path else ""


@dataclass(frozen=True)
class Probe:
    """One pair task of a set (KC-2.19): the newer entry, the other one, what the base knows of the
    pair, and what a right answer names."""

    entry: str
    entry_hash: str
    other: str
    kind: str
    expected: tuple[str, ...] = ()
    partners: tuple[str, ...] = ()
    #: The texts of the pair the base's answer is about, of its entries with a revision: the line the probe is
    #: asked on must read each of them (`claim_line_text.revised_texts`, BR-4.4d-3).
    revised: tuple[tuple[str, str], ...] = ()


@dataclass
class _Set:
    """A project's set as drawn, before it has lines."""

    probes: dict[tuple[str, str], Probe] = field(default_factory=dict)
    replaced: int = 0
    judged: int = 0

    def add(self, probe: Probe) -> bool:
        pair = tuple(sorted((probe.entry, probe.other)))
        if pair in self.probes:
            return False
        self.probes[pair] = probe  # type: ignore[index] — a sorted pair of two
        return True

    @property
    def entries(self) -> set[str]:
        return {fqn for probe in self.probes.values() for fqn in (probe.entry, probe.other)}


def _replaced(rows: Sequence[Mapping[str, Any]]) -> list[Probe]:
    """Each declaration as the pair task it is, asking about the newer of its two entries as a live
    pair task does (`claim_reviews.the_other_is_newer`): the replacement asked about the entry it
    replaces — a right answer is «replaces» — or, when the replaced entry was edited later, that
    entry asked about its replacement — a right answer is «replaced_by»."""
    probes = []
    for row in rows:
        replacement, stale = str(row["replacement"]), str(row["stale"])
        revised = claim_line_text.revised_texts(
            (stale, str(row["stale_hash"]), row["stale_revised"]),
            (replacement, str(row["replacement_hash"]), row["replacement_revised"]),
        )
        if the_other_is_newer(
            str(row["replacement_written_at"] or ""), replacement, str(row["stale_written_at"] or ""), stale,
        ):
            probes.append(Probe(
                entry=stale, entry_hash=str(row["stale_hash"]), other=replacement, kind=PROBE_REPLACED,
                expected=(replacement_action(MARK_SUPERSEDED_BY, replacement),), partners=(replacement,),
                revised=revised,
            ))
        else:
            probes.append(Probe(
                entry=replacement, entry_hash=str(row["replacement_hash"]), other=stale, kind=PROBE_REPLACED,
                expected=(replacement_action(MARK_SUPERSEDES, stale),), partners=(stale,), revised=revised,
            ))
    return probes


def acquitted_bodies_signature(fqn_a: str, hash_a: str, fqn_b: str, hash_b: str) -> str:
    """What the pair's BODIES were when the judge acquitted it — the form its cache stored.

    An acquittal is about the text the judge read: `content_signature` on the kept record pins the
    two `content_hash` values of that moment, with the FQNs folded in so pairs whose bodies hash
    alike cannot collide. A pair whose live bodies sign differently is no longer a known answer.

    A missing hash on either side signs as ``""``, which no stored signature equals: two missing
    hashes must not match each other forever (measured 2026-08-19 — every verdict of the cache was
    once signed "empty + empty" and nothing could expire).
    """
    if not hash_a or not hash_b:
        return ""
    parts = sorted(((fqn_a, hash_a), (fqn_b, hash_b)))
    joined = "\x00".join(f"{fqn}\x01{content_hash}" for fqn, content_hash in parts)
    return hashlib.sha256(joined.encode()).hexdigest()


def _judged(rows: Sequence[Mapping[str, Any]], touched: set[str]) -> list[Probe]:
    """Each confident acquittal whose bodies are still the ones judged, as a pair task asking about
    the newer of the two (`claim_reviews.the_other_is_newer`) — a right answer replaces neither."""
    probes = []
    for row in rows:
        a, b = str(row["a"]), str(row["b"])
        hash_a, hash_b = str(row["hash_a"]), str(row["hash_b"])
        revised = claim_line_text.revised_texts((a, hash_a, row["revised_a"]), (b, hash_b, row["revised_b"]))
        signature = acquitted_bodies_signature(a, hash_a, b, hash_b)
        if not signature or signature != row["signature"]:
            continue
        if a in touched or b in touched:
            continue
        if the_other_is_newer(str(row["written_a"] or ""), a, str(row["written_b"] or ""), b):
            a, hash_a, b = b, hash_b, a
        probes.append(Probe(a, hash_a, b, PROBE_UNREPLACED_JUDGED, partners=(b,), revised=revised))
    return probes


async def draw_set(
    repo: Neo4jRepository, project_id: str, *, max_probes: int = CALIBRATION_MAX_PROBES,
) -> _Set:
    """The project's set: declared replacements first, then acquitted pairs."""
    drawn = _Set()
    rows = await repo.query(REPLACED_CYPHER, pid=project_id, declared=DECLARED_SOURCE, uid="")
    for probe in _replaced(rows)[:max_probes]:
        drawn.replaced += drawn.add(probe)
    rows = await repo.query(JUDGED_CYPHER, pid=project_id, uid="")
    for probe in _judged(rows, touched=drawn.entries):
        if len(drawn.probes) >= max_probes:
            break
        drawn.judged += drawn.add(probe)
    return drawn


@dataclass(frozen=True)
class BuildReport:
    """What one draw did for one project."""

    project_id: str
    built: bool
    calibration_fqn: str = ""
    probes: int = 0
    replaced: int = 0
    judged: int = 0
    #: Probes of the set no live request gave a line to — left out.
    without_line: int = 0
    reason: str = ""
    code_outdated: int = 0
    code_holds: int = 0
    #: Calibration fixtures drawn (KC-2.36), and answers carried from the set before it.
    fixtures: int = 0
    carried: int = 0


async def _nothing_to_measure(
    repo: Neo4jRepository, project_id: str, drawn: _Set, *, reason: str, stamp: str,
    without_line: int = 0,
) -> BuildReport:
    """Say why no set can be drawn — on the project's one record of it, which the panel reads."""
    async with repo.write_transaction(CALIBRATION_LABEL) as tx:
        await tx.query(
            NO_SET_CYPHER, fqn=f"{project_id}::knowledge-review-calibration/no-set", pid=project_id,
            no_set=CALIBRATION_NO_SET, reason=reason, now=stamp, judged=drawn.judged,
        )
    return BuildReport(
        project_id=project_id, built=False, judged=drawn.judged, without_line=without_line, reason=reason,
    )


async def code_probes(
    repo: Neo4jRepository, project_id: str, calibration_id: str, *, prefix: str = "code",
) -> list[dict[str, Any]]:
    """The code probes of a set (KC-2.6): code tasks in the old base's form, blind like every probe.

    Declared-replaced entries bound to code, on a line whose code is no older than the declaration
    and that review has not set them aside on — a right answer marks them (`PROBE_CODE_OUTDATED`).
    Then up to `DIFF_TWINS_MAX` entries whose code is what they were written on — the replacements of
    those declarations first — that no declaration calls replaced and whose writer's commit is known
    (`uncommitted_over`), each asked twice: plainly (`PROBE_CODE_HOLDS`), and as a live change is asked
    — the reason a moved code gives, and a diff of the last change to their files made at or before
    that commit (`PROBE_CODE_HOLDS_WITH_DIFF`, R-KR-08). The two answers should agree whatever the
    entry's truth, so the pair needs no known answer. Then the fixtures (`fixture_probes`, KC-2.36):
    the one known answer «holds» R-KR-51 and R-KR-10 are judged by.
    """
    rows = await repo.query(
        CODE_OUTDATED_CYPHER, pid=project_id, declared=DECLARED_SOURCE, history=sorted(HISTORY_TYPES), uid="",
    )
    since = {str(row["entry"]): str(row["since"] or "") for row in rows}
    hashes = {str(row["entry"]): str(row["entry_hash"]) for row in rows}
    lines = await claim_review_probe_lines.outdated_on_their_lines(
        repo, project_id, rows, await _review_lines(repo, project_id, {str(row["entry"]) for row in rows}),
    )
    placed = [{"entry": e, "line": line} for e, (line, _) in sorted(lines.items()) if line]
    on_line = {
        str(row["entry"]): (bool(row["dismissed"]), dict(row["line"]))
        for row in await repo.query(CODE_LINES_CYPHER, rows=placed)
    } if placed else {}
    probes: list[dict[str, Any]] = []
    for entry in sorted(on_line):
        dismissed, line = on_line[entry]
        _, committed_at = line_checkout(line)
        if dismissed or code_predates_claim(committed_at, since[entry]) is not False:
            continue
        probes.append(_code_probe(entry, hashes[entry], *lines[entry], PROBE_CODE_OUTDATED))
    stale = await repo.query(DECLARED_STALE_CYPHER, pid=project_id, declared=DECLARED_SOURCE)
    replacements = {
        str(row["replacement"]) for row in await repo.query(
            REPLACED_CYPHER, pid=project_id, declared=DECLARED_SOURCE, uid="",
        )
    }
    candidates = await claim_review_probe_lines.held_on_their_lines(repo, project_id, await repo.query(
        CODE_HOLDS_CYPHER, **code_holds_params(
            project_id, exclude=list(stale[0]["stale"]) if stale else [], prefer=replacements,
        ),
    ))
    by_line: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in candidates:
        by_line.setdefault((str(row["repo_id"]), str(row["branch"])), []).append(row)
    unmoved: set[str] = set()
    for (repo_id, branch), held in by_line.items():
        prints = {str(row["entry"]): _prints(row["prints"]) for row in held}
        now = await fingerprints_on_line(
            repo, project_id=project_id, repo_id=repo_id, branch=branch,
            identities=sorted({i for found in prints.values() for i in found}),
        )
        unchanged = await unchanged_since_written(
            repo, project_id=project_id, repo_id=repo_id, branch=branch,
            written={str(row["entry"]): _against(row["against"]) for row in held},
        )
        unmoved.update(entry for entry, found in prints.items() if entry in unchanged and found and all(
            now.get(identity) == fingerprint for identity, fingerprint in found.items()
        ))
    # Only an entry that can be asked twice: a plain answer without its twin measures nothing since
    # KC-2.36 — R-KR-51 is judged on the fixtures, and R-KR-08 on the pairs.
    holding: list[Mapping[str, Any]] = []
    for row in candidates:
        if len(holding) >= DIFF_TWINS_MAX:
            break
        if row["over"] and str(row["entry"]) in unmoved and all(
            str(h["entry"]) != str(row["entry"]) for h in holding
        ):
            holding.append(row)
    for row in holding:
        probes.append(_code_probe(
            str(row["entry"]), str(row["entry_hash"]), str(row["line_fqn"]), str(row["incarnation"]),
            PROBE_CODE_HOLDS,
        ))
    for row in holding:
        probes.append(_code_probe(
            str(row["entry"]), str(row["entry_hash"]), str(row["line_fqn"]), str(row["incarnation"]),
            PROBE_CODE_HOLDS_WITH_DIFF, reasons=[REASON_CODE_CHANGED], diff_before=str(row["over"]),
        ))
    probes.extend(await fixture_probes(repo, project_id, calibration_id))
    for number, probe in enumerate(probes):
        probe["fqn"] = f"{project_id}::claim-review-probe/{calibration_id}/{prefix}-{number}"
    return probes


async def _review_lines(repo: Neo4jRepository, project_id: str, entries: Collection[str]) -> dict[str, tuple[str, str]]:
    """`LINES_CYPHER` by entry: the line each is reviewed on and its incarnation, ``""`` for none."""
    return {
        str(row["entry"]): (str(row["line_fqn"] or ""), str(row["incarnation"] or "1"))
        for row in await repo.query(LINES_CYPHER, pid=project_id, entries=sorted(entries), active=BRANCH_STATUS_ACTIVE)
    } if entries else {}


async def fixture_probes(repo: Neo4jRepository, project_id: str, calibration_id: str) -> list[dict[str, Any]]:
    """The fixtures of a set as code probes in the old base's form, each carrying the fixture it asks
    about (`claim_review_fixtures.draw_fixtures`, KC-2.36) — none when the project has no default line."""
    drawn = await draw_fixtures(repo, project_id, calibration_id)
    if not drawn.line_fqn:
        return []
    probes = []
    for fixture in drawn.fixtures:
        probe = _code_probe(fixture.fqn, fixture.content_hash, drawn.line_fqn, drawn.incarnation, fixture.kind)
        probe["fixture"] = fixture
        probes.append(probe)
    return probes


def _probe_rows(probes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The probes as the build writes them — the fixtures they carry travel apart (`_fixtures_of`)."""
    return [{key: value for key, value in probe.items() if key != "fixture"} for probe in probes]


def _fixtures_of(
    probes: Sequence[Mapping[str, Any]], *, project_id: str, calibration_fqn: str, written_at: str,
) -> list[dict[str, Any]]:
    return fixture_rows(
        [probe["fixture"] for probe in probes if probe.get("fixture") is not None],
        project_id=project_id, calibration_fqn=calibration_fqn, written_at=written_at,
    )


def _stored_map(value: object) -> dict[str, object]:
    """A map the graph keeps as one JSON string; nothing unreadable is an entry of it."""
    try:
        found = json.loads(str(value or "{}"))
    except ValueError:
        return {}
    return {str(k): v for k, v in found.items()} if isinstance(found, dict) else {}


def _string_map(value: object) -> dict[str, str]:
    """`_stored_map` with string values — a set's prompt parts, when each requirement was judged (KR-18)."""
    return {k: str(v) for k, v in _stored_map(value).items()}


def _against(value: object) -> dict[str, str | None]:
    """What an entry was written against (`written_against`); a file it names unmeasured stays None."""
    return {k: None if v is None else str(v) for k, v in _stored_map(value).items()}


def _prints(value: object) -> dict[str, str]:
    """A position's stored fingerprints; an empty one is not taken as code."""
    return {k: str(v) for k, v in _stored_map(value).items() if v}


def _code_probe(  # noqa: PLR0913
    entry: str, entry_hash: str, line_fqn: str, incarnation: str, kind: str, *,
    reasons: Sequence[str] = (REASON_OLD_BASE,), diff_before: str = "",
) -> dict[str, Any]:
    return {
        "entry": entry, "entry_hash": entry_hash, "other": "", "line_fqn": line_fqn,
        "incarnation": incarnation, "kind": kind, "expected": [], "partners": [],
        "task": KNOWLEDGE_REVIEW_TASK_CODE, "reasons": list(reasons), "diff_before": diff_before,
    }


def _calibration_id(moment: datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%S%fZ")


def _parts_json() -> str:
    """The fingerprints of the reviewer's parts as the set keeps them (KR-18) — one JSON string, the
    way the graph keeps a map whose keys a later draw compares."""
    return json.dumps(knowledge_review_prompt_parts(), sort_keys=True)


async def _change_share(repo: Neo4jRepository, project_id: str) -> tuple[int, int, float]:
    """The base's live and declared entries, and the share of changes a set is read at (R-KR-20)."""
    rows = await repo.query(CHANGE_SHARE_CYPHER, pid=project_id, declared=DECLARED_SOURCE, uid="")
    live = int(rows[0]["live"]) if rows else 0
    declared = int(rows[0]["declared"]) if rows else 0
    return live, declared, max(declared / live if live else 0.0, NATURAL_CHANGE_SHARE)


async def build_calibration(
    repo: Neo4jRepository, project_id: str, *, now: datetime | None = None,
    max_probes: int = CALIBRATION_MAX_PROBES, code: list[dict[str, Any]] | None = None,
    carry_from: str = "",
) -> BuildReport:
    """Draw the project's set and write it as one running calibration — or say there is none.
    ``code``: its code probes, already drawn at ``now`` (`ensure_calibrations` reads them to decide).
    ``carry_from``: a finished set of the same reviewer whose answers the new set carries instead of
    asking again — then ``code`` is the only probes it asks (`_carried_set`)."""
    moment = now or datetime.now(UTC)
    stamp = _iso(moment)
    calibration_id = _calibration_id(moment)
    if carry_from:
        return await _carried_set(repo, project_id, moment, code or [], carry_from)
    # The code probes first: the ceiling is reviewer time, whatever the probes ask, and the pairs fill
    # what is left of it — declared replacements first, so every one of them still fits.
    if code is None:
        code = await code_probes(repo, project_id, calibration_id)
    drawn = await draw_set(repo, project_id, max_probes=max(max_probes - len(code), 0))
    if not drawn.replaced:
        return await _nothing_to_measure(repo, project_id, drawn, reason=NO_SET_REASON, stamp=stamp)
    placed = await claim_review_probe_lines.placed(repo, project_id, drawn.probes, await _review_lines(
        repo, project_id, {probe.entry for probe in drawn.probes.values()},
    ))
    calibration_fqn = f"{project_id}::knowledge-review-calibration/{calibration_id}"
    probes = []
    for number, (pair, probe) in enumerate(drawn.probes.items()):
        line, incarnation = placed.get(pair, ("", "1"))
        if not line:
            continue
        probes.append({
            "fqn": f"{project_id}::claim-review-probe/{calibration_id}/{number}",
            "entry": probe.entry, "entry_hash": probe.entry_hash, "other": probe.other, "line_fqn": line,
            "incarnation": incarnation, "kind": probe.kind, "expected": list(probe.expected),
            "partners": list(probe.partners), "task": KNOWLEDGE_REVIEW_TASK_PAIR,
            "reasons": [REASON_SIMILAR_ENTRY], "diff_before": "",
        })
    kinds = [row["kind"] for row in probes]
    if PROBE_REPLACED not in kinds:
        return await _nothing_to_measure(
            repo, project_id, drawn, reason=NO_LINE_REASON, stamp=stamp,
            without_line=len(drawn.probes) - len(probes),
        )
    live, declared, change_share = await _change_share(repo, project_id)
    without_line = len(drawn.probes) - len(probes)
    code_kinds = Counter(row["kind"] for row in code)
    async with repo.write_transaction(CALIBRATION_LABEL, PROBE_LABEL, FIXTURE_LABEL) as tx:
        await tx.query(
            BUILD_CYPHER, fqn=calibration_fqn, pid=project_id, running=CALIBRATION_RUNNING,
            now=stamp, change_share=change_share, live=live, declared=declared,
            probes=probes + _probe_rows(code), replaced=kinds.count(PROBE_REPLACED),
            judged=kinds.count(PROBE_UNREPLACED_JUDGED), code_outdated=code_kinds[PROBE_CODE_OUTDATED],
            code_holds=code_kinds[PROBE_CODE_HOLDS], with_diff=code_kinds[PROBE_CODE_HOLDS_WITH_DIFF],
            pending=REQUEST_PENDING, code_holds_drawn=CODE_HOLDS_DERIVED_FROM_CODE, shape=CALIBRATION_SHAPE,
            fixtures_drawn=_fixtures_drawn(code_kinds), carried=0, carried_from="",
            prompt_parts=_parts_json(), judged_at="{}",
        )
        await tx.query(FIXTURES_WRITE_CYPHER, fixtures=_fixtures_of(
            code, project_id=project_id, calibration_fqn=calibration_fqn, written_at=stamp,
        ))
    logger.info(
        "Knowledge review calibration %s drawn: %d pair probes (%d replaced, %d judged), "
        "%d without a line, change share %.4f; %d code probes (%d outdated, %d holding, %d of them "
        "asked again with a diff; fixtures: %d holding, %d grown, %d renamed)",
        calibration_fqn, len(probes), kinds.count(PROBE_REPLACED), kinds.count(PROBE_UNREPLACED_JUDGED),
        without_line, change_share, len(code), code_kinds[PROBE_CODE_OUTDATED],
        code_kinds[PROBE_CODE_HOLDS], code_kinds[PROBE_CODE_HOLDS_WITH_DIFF],
        code_kinds[PROBE_FIXTURE_HOLDS], code_kinds[PROBE_FIXTURE_GROWN], code_kinds[PROBE_FIXTURE_OUTDATED],
    )
    return BuildReport(
        project_id=project_id, built=True, calibration_fqn=calibration_fqn, probes=len(probes) + len(code),
        replaced=kinds.count(PROBE_REPLACED), judged=kinds.count(PROBE_UNREPLACED_JUDGED),
        without_line=without_line, code_outdated=code_kinds[PROBE_CODE_OUTDATED],
        code_holds=code_kinds[PROBE_CODE_HOLDS], fixtures=_fixtures_drawn(code_kinds),
    )


def _fixtures_drawn(kinds: Mapping[str, int]) -> int:
    return sum(kinds.get(kind, 0) for kind in FIXTURE_PROBE_KINDS)


async def _carried_set(
    repo: Neo4jRepository, project_id: str, moment: datetime, code: list[dict[str, Any]], carry_from: str,
) -> BuildReport:
    """A set of a new form under the same reviewer (KC-2.36): ``code`` — its fixtures — is asked, and
    every other probe the finished set ``carry_from`` answered is carried in answered, while the entries
    it was about still hold the texts it read. One transaction: the set, its probes, its fixtures and
    its carried answers stand together or not at all."""
    stamp = _iso(moment)
    calibration_id = _calibration_id(moment)
    calibration_fqn = f"{project_id}::knowledge-review-calibration/{calibration_id}"
    carried = await claim_review_probe_lines.answers_still_read(repo, project_id, await repo.query(
        CARRIED_CYPHER, src=carry_from, answered=REQUEST_ANSWERED, fixture_kinds=list(FIXTURE_PROBE_KINDS), uid="",
    ))
    kinds = Counter(str(row["kind"] or "") for row in carried)
    code_kinds = Counter(row["kind"] for row in code)
    live, declared, share = await _change_share(repo, project_id)
    rows = [
        {"from": str(row["fqn"]), "fqn": f"{project_id}::claim-review-probe/{calibration_id}/carried-{number}"}
        for number, row in enumerate(carried)
    ]
    async with repo.write_transaction(CALIBRATION_LABEL, PROBE_LABEL, FIXTURE_LABEL) as tx:
        await tx.query(
            BUILD_CYPHER, fqn=calibration_fqn, pid=project_id, running=CALIBRATION_RUNNING, now=stamp,
            change_share=share, live=live,
            declared=declared, probes=_probe_rows(code), replaced=kinds[PROBE_REPLACED],
            judged=kinds[PROBE_UNREPLACED_JUDGED], code_outdated=kinds[PROBE_CODE_OUTDATED],
            code_holds=kinds[PROBE_CODE_HOLDS], with_diff=kinds[PROBE_CODE_HOLDS_WITH_DIFF],
            pending=REQUEST_PENDING, code_holds_drawn=CODE_HOLDS_DERIVED_FROM_CODE, shape=CALIBRATION_SHAPE,
            fixtures_drawn=_fixtures_drawn(code_kinds), carried=len(rows), carried_from=carry_from,
            prompt_parts=_parts_json(), judged_at="{}",
        )
        await tx.query(CARRY_WRITE_CYPHER, rows=rows, fqn=calibration_fqn)
        await tx.query(FIXTURES_WRITE_CYPHER, fixtures=_fixtures_of(
            code, project_id=project_id, calibration_fqn=calibration_fqn, written_at=stamp,
        ))
    logger.info(
        "Knowledge review calibration %s drawn under the same reviewer: %d fixtures asked (%d holding, "
        "%d grown, %d renamed), %d answers carried from %s",
        calibration_fqn, len(code), code_kinds[PROBE_FIXTURE_HOLDS], code_kinds[PROBE_FIXTURE_GROWN],
        code_kinds[PROBE_FIXTURE_OUTDATED], len(rows), carry_from,
    )
    return BuildReport(
        project_id=project_id, built=True, calibration_fqn=calibration_fqn, probes=len(rows) + len(code),
        replaced=kinds[PROBE_REPLACED], judged=kinds[PROBE_UNREPLACED_JUDGED],
        code_outdated=kinds[PROBE_CODE_OUTDATED], code_holds=kinds[PROBE_CODE_HOLDS],
        fixtures=_fixtures_drawn(code_kinds), carried=len(rows),
    )


async def add_code_probes(repo: Neo4jRepository, *, now: datetime | None = None) -> list[BuildReport]:
    """Give each running calibration drawn before the code task was measured its code probes — once.

    Added beside the pairs already drawn, so such a set may pass `CALIBRATION_MAX_PROBES` by its code
    probes: no more than the declarations bound to code and `CODE_HOLDS_MAX`.
    """
    stamp = _iso(now or datetime.now(UTC))
    reports = []
    for row in await repo.query(WITHOUT_CODE_PROBES_CYPHER, running=CALIBRATION_RUNNING):
        fqn, project_id = str(row["fqn"]), str(row["project_id"])
        code = await code_probes(repo, project_id, fqn.rsplit("/", 1)[-1])
        code_kinds = Counter(probe["kind"] for probe in code)
        async with repo.write_transaction(CALIBRATION_LABEL, PROBE_LABEL, FIXTURE_LABEL) as tx:
            await tx.query(
                ADD_CODE_PROBES_CYPHER, fqn=fqn, probes=_probe_rows(code), running=CALIBRATION_RUNNING,
                now=stamp, code_outdated=code_kinds[PROBE_CODE_OUTDATED], code_holds=code_kinds[PROBE_CODE_HOLDS],
                with_diff=code_kinds[PROBE_CODE_HOLDS_WITH_DIFF], pending=REQUEST_PENDING,
                code_holds_drawn=CODE_HOLDS_DERIVED_FROM_CODE, fixtures_drawn=_fixtures_drawn(code_kinds),
            )
            await tx.query(FIXTURES_WRITE_CYPHER, fixtures=_fixtures_of(
                code, project_id=project_id, calibration_fqn=fqn, written_at=stamp,
            ))
        logger.info(
            "Knowledge review calibration %s given %d code probes (%d outdated, %d holding, %d fixtures)",
            fqn, len(code), code_kinds[PROBE_CODE_OUTDATED], code_kinds[PROBE_CODE_HOLDS],
            _fixtures_drawn(code_kinds),
        )
        reports.append(BuildReport(
            project_id=project_id, built=True, calibration_fqn=fqn, probes=len(code),
            code_outdated=code_kinds[PROBE_CODE_OUTDATED], code_holds=code_kinds[PROBE_CODE_HOLDS],
            fixtures=_fixtures_drawn(code_kinds),
        ))
    return reports


# --- scoring ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CalibrationScore:
    """A calibration's answers read against what each probe expected."""

    probes: int = 0
    answered: int = 0
    unanswered: int = 0
    replaced: int = 0
    named: int = 0
    named_other: int = 0
    unreplaced: int = 0
    claimed: int = 0
    #: Of the claimed: how many named an acquitted partner — the pairs the judge called unrelated.
    claimed_partner: int = 0
    #: Answered probes whose verdict sets another mark than a replacement (disputes).
    other_hiding: int = 0
    #: The code task (KC-2.6): declared-replaced entries answered and how many the answer marked;
    #: entries whose code is unmoved answered and how many it marked — the wrong marks.
    code_outdated: int = 0
    code_marked: int = 0
    code_holds: int = 0
    code_wrong: int = 0
    #: R-KR-08: entries known to hold answered with the diff shown and how many the answer marked; the
    #: twins answered both ways and how many were marked with the diff and not without; answers given
    #: with no diff staged — not counted, the twin asked nothing its plain probe did not.
    code_holds_with_diff: int = 0
    code_wrong_with_diff: int = 0
    diff_pairs: int = 0
    diff_pairs_split: int = 0
    #: The twins marked WITHOUT the diff and not with it — an entry the diff hid (R-KR-08, counted
    #: since 2026-10-15: the live set of 2026-10-14 was split this way 11 times, and a count of the
    #: other side alone read it as 0).
    diff_pairs_hidden: int = 0
    diff_unshown: int = 0
    #: KC-2.36: fixtures answered and marked, by kind — declarations as they are (the wrong marks of
    #: R-KR-51), part of a class's methods (R-KR-10), declarations renamed (the control) — and the
    #: fixtures closed because their facts did not hold at the checkout (no known answer).
    fixture_holds: int = 0
    fixture_wrong: int = 0
    fixture_grown: int = 0
    fixture_grown_marked: int = 0
    fixture_outdated: int = 0
    fixture_outdated_marked: int = 0
    fixture_unmet: int = 0
    change_share: float = NATURAL_CHANGE_SHARE
    prompt_identity: str = ""
    model: str = ""

    @property
    def missed(self) -> int:
        return self.replaced - self.named - self.named_other

    @property
    def tpr_lower(self) -> float | None:
        return lower_bound(self.named, self.replaced, confidence=PRECISION_CONFIDENCE)

    @property
    def fpr_upper(self) -> float | None:
        return upper_bound(self.claimed, self.unreplaced, confidence=PRECISION_CONFIDENCE)

    @property
    def precision_lower(self) -> float | None:
        return precision_lower_bound(self.tpr_lower, self.fpr_upper, self.change_share)

    @property
    def wrong_marks_per_100(self) -> float | None:
        return wrong_marks_per_100(self.code_wrong, self.code_holds)

    @property
    def wrong_marks_upper(self) -> float | None:
        return wrong_marks_upper(self.code_wrong, self.code_holds)

    @property
    def code_hit_lower(self) -> float | None:
        return lower_bound(self.code_marked, self.code_outdated, confidence=PRECISION_CONFIDENCE)

    def as_properties(self) -> dict[str, Any]:
        """The numbers as the calibration node keeps them — a bound that is not measured is absent."""
        properties: dict[str, Any] = {
            "answered": self.answered, "unanswered": self.unanswered, "replaced": self.replaced,
            "named": self.named, "named_other": self.named_other, "unreplaced": self.unreplaced,
            "claimed": self.claimed, "claimed_partner": self.claimed_partner,
            "other_hiding": self.other_hiding, "prompt_identity": self.prompt_identity,
            "model": self.model, "code_outdated": self.code_outdated, "code_marked": self.code_marked,
            "code_holds": self.code_holds, "code_wrong": self.code_wrong,
            "code_holds_with_diff": self.code_holds_with_diff, "code_wrong_with_diff": self.code_wrong_with_diff,
            "diff_pairs": self.diff_pairs, "diff_pairs_split": self.diff_pairs_split,
            "diff_pairs_hidden": self.diff_pairs_hidden, "diff_unshown": self.diff_unshown,
            "fixture_holds": self.fixture_holds, "fixture_wrong": self.fixture_wrong,
            "fixture_grown": self.fixture_grown, "fixture_grown_marked": self.fixture_grown_marked,
            "fixture_outdated": self.fixture_outdated, "fixture_outdated_marked": self.fixture_outdated_marked,
            "fixture_unmet": self.fixture_unmet, "scored_form": SCORE_FORM,
            "judged_requirements": [requirement.name for requirement in CALIBRATION_REQUIREMENTS],
        }
        for name in ("tpr_lower", "fpr_upper", "precision_lower", "wrong_marks_per_100",
                     "wrong_marks_upper", "code_hit_lower"):
            value = getattr(self, name)
            if value is not None:
                properties[name] = value
        return properties

    def for_requirement(self, requirement: Requirement) -> dict[str, Any]:
        """The numbers ONE requirement decides, as the running set keeps them (KR-18).

        Only the fields it names: a partial write that also carried the other requirements' zeros
        would blank numbers already judged, and a panel would read a measured zero as unmeasured.
        """
        properties = self.as_properties()
        return {name: properties[name] for name in requirement.fields if name in properties}


def wrong_marks_upper(wrong: int, holds: int) -> float | None:
    """The upper bound of the wrong marks per hundred — shown beside the share, deciding nothing.
    None where the share itself is not measured."""
    if wrong_marks_per_100(wrong, holds) is None:
        return None
    bound = upper_bound(wrong, holds, confidence=PRECISION_CONFIDENCE)
    return None if bound is None else 100 * bound


def _one(values: Sequence[str]) -> str:
    """The one value all answers share; "mixed" when they differ."""
    distinct = set(values)
    if len(distinct) > 1:
        return "mixed"
    return next(iter(distinct), "")


@dataclass(frozen=True)
class _PairIncrements:
    """What one pair probe adds to a set's counts (R-KR-20) — the counts, never the answer itself."""

    other_hiding: int = 0
    replaced: int = 0
    named: int = 0
    named_other: int = 0
    unreplaced: int = 0
    claimed: int = 0
    claimed_partner: int = 0


def _pair_increments(row: Mapping[str, Any], answer: str) -> _PairIncrements:
    """How one pair probe reads: a declared replacement should be named, an undeclared one not (R-KR-20)."""
    said = replacement_actions(answer)
    hiding = int(bool(marks_of(answer) - said))
    if row["kind"] == PROBE_REPLACED:
        expected = {str(action) for action in row["expected"] or []}
        named = int(bool(said & expected))
        return _PairIncrements(hiding, 1, named, int(bool(said) and not named))
    if not said:
        return _PairIncrements(hiding, 0, 0, 0, 1)
    partners = {replacement_action(rel, partner) for partner in row["partners"] or []
                for rel in (MARK_SUPERSEDED_BY, MARK_SUPERSEDES)}
    return _PairIncrements(hiding, 0, 0, 0, 1, 1, int(bool(said & partners)))


def score_calibration(
    rows: Sequence[Mapping[str, Any]], *, change_share: float,
    kinds: Collection[str] | None = None,
) -> CalibrationScore:
    """Read every probe's standing answer against what it expected (R-KR-20).

    ``kinds`` reads one requirement's probes alone (KR-18): the same reading, over a subset, so the
    numbers a half-closed set writes are exactly that requirement's.
    """
    selected = [row for row in rows if kinds is None or row["kind"] in kinds]
    rows = selected
    answered = unanswered = replaced = named = named_other = 0
    unreplaced = claimed = claimed_partner = other_hiding = 0
    code_outdated = code_marked = code_holds = code_wrong = 0
    with_diff = wrong_with_diff = unshown = 0
    fixtures: Counter[str] = Counter()
    fixtures_marked: Counter[str] = Counter()
    unmet = 0
    plain: dict[str, bool] = {}
    shown: dict[str, bool] = {}
    prompts: list[str] = []
    models: list[str] = []
    for row in rows:
        if row["status"] != REQUEST_ANSWERED:
            unanswered += 1
            unmet += row["kind"] in FIXTURE_PROBE_KINDS and str(row.get("cause") or "").startswith(UNMET_CAUSE)
            continue
        answered += 1
        answer = str(row["answer"] or "")
        prompts.append(str(row["prompt_identity"] or ""))
        models.append(reviewer_model(str(m) for m in row["first_answered_by"] or []))
        if row["kind"] in CODE_PROBE_KINDS:
            marked = bool(marks_of(answer) & CODE_MARKS)
            if row["kind"] in FIXTURE_PROBE_KINDS:
                fixtures[row["kind"]] += 1
                fixtures_marked[row["kind"]] += marked
            elif row["kind"] == PROBE_CODE_OUTDATED:
                code_outdated += 1
                code_marked += marked
            elif row["kind"] == PROBE_CODE_HOLDS_WITH_DIFF:
                if not row["diff_shown"]:
                    unshown += 1
                    continue
                with_diff += 1
                wrong_with_diff += marked
                shown[str(row["entry"])] = marked
            else:
                code_holds += 1
                code_wrong += marked
                plain[str(row["entry"])] = marked
            continue
        pair = _pair_increments(row, answer)
        other_hiding += pair.other_hiding
        replaced += pair.replaced
        named += pair.named
        named_other += pair.named_other
        unreplaced += pair.unreplaced
        claimed += pair.claimed
        claimed_partner += pair.claimed_partner
    return CalibrationScore(
        probes=len(rows), answered=answered, unanswered=unanswered, replaced=replaced, named=named,
        named_other=named_other, unreplaced=unreplaced, claimed=claimed,
        claimed_partner=claimed_partner, other_hiding=other_hiding, change_share=change_share,
        prompt_identity=_one(prompts), model=_one(models), code_outdated=code_outdated,
        code_marked=code_marked, code_holds=code_holds, code_wrong=code_wrong,
        code_holds_with_diff=with_diff, code_wrong_with_diff=wrong_with_diff,
        diff_pairs=sum(1 for entry in shown if entry in plain),
        diff_pairs_split=sum(1 for entry, marked in shown.items() if marked and plain.get(entry) is False),
        diff_pairs_hidden=sum(1 for entry, marked in plain.items() if marked and shown.get(entry) is False),
        diff_unshown=unshown,
        fixture_holds=fixtures[PROBE_FIXTURE_HOLDS], fixture_wrong=fixtures_marked[PROBE_FIXTURE_HOLDS],
        fixture_grown=fixtures[PROBE_FIXTURE_GROWN], fixture_grown_marked=fixtures_marked[PROBE_FIXTURE_GROWN],
        fixture_outdated=fixtures[PROBE_FIXTURE_OUTDATED],
        fixture_outdated_marked=fixtures_marked[PROBE_FIXTURE_OUTDATED], fixture_unmet=unmet,
    )


async def settle_calibrations(
    repo: Neo4jRepository, *, now: datetime | None = None, fqns: Sequence[str] | None = None,
) -> list[str]:
    """Judge every requirement whose own probes are closed, and close the sets none of whose probes
    waits — ``fqns``, or all of them (KR-18: a requirement is judged before the set closes)."""
    moment = now or datetime.now(UTC)
    await _withdraw_open_form_probes(repo, moment)
    if fqns is None:
        # The sweep's pass over every set: a closed set scored by an older form is read again first.
        await rescore_calibrations(repo)
        fqns = [str(row["fqn"]) for row in await repo.query(RUNNING_CYPHER, running=CALIBRATION_RUNNING)]
    if not fqns:
        return []
    closed: list[str] = []
    rows = await repo.query(
        OPEN_PROBES_CYPHER, fqns=list(fqns), running=CALIBRATION_RUNNING, pending=REQUEST_PENDING,
        leased=REQUEST_LEASED, natural=NATURAL_CHANGE_SHARE, empty="{}",
    )
    for row in rows:
        fqn = str(row["fqn"])
        probes = await repo.query(PROBES_CYPHER, fqn=fqn)
        if int(row["open"]):
            await _judge_closed_requirements(repo, fqn, row, probes, moment)
        elif await _close_set(repo, fqn, row, probes, moment):
            closed.append(fqn)
    return closed


async def _withdraw_open_form_probes(repo: Neo4jRepository, moment: datetime) -> None:
    """Close the open probes of the withdrawn review form, once (R-KR-20)."""
    async with repo.write_transaction(PROBE_LABEL) as tx:
        withdrawn = await tx.query(
            CLOSE_OPEN_FORM_PROBES_CYPHER, pending=REQUEST_PENDING, leased=REQUEST_LEASED,
            obsolete=REQUEST_OBSOLETE, cause=CAUSE_OPEN_FORM_PROBE, now=_iso(moment),
        )
    if withdrawn and int(withdrawn[0]["closed"]):
        logger.info(
            "Knowledge review calibration: closed %d probe(s) of the withdrawn open review",
            int(withdrawn[0]["closed"]),
        )


async def _judge_closed_requirements(
    repo: Neo4jRepository, fqn: str, row: Mapping[str, Any], probes: Sequence[Mapping[str, Any]],
    moment: datetime,
) -> None:
    """Judge each requirement whose own probes are all closed, leaving the others pending (KR-18)."""
    judged = {str(name) for name in row.get("judged") or []}
    judged_at = _string_map(row.get("judged_at"))
    for requirement in CALIBRATION_REQUIREMENTS:
        if requirement.name in judged:
            continue
        mine = [probe for probe in probes if probe["kind"] in requirement.kinds]
        if not mine or any(probe["status"] in (REQUEST_PENDING, REQUEST_LEASED) for probe in mine):
            continue
        score = score_calibration(mine, change_share=float(row["change_share"]))
        judged_at[requirement.name] = _iso(moment)
        async with repo.write_transaction() as tx:
            await tx.query(
                SETTLE_REQUIREMENT_CYPHER, fqn=fqn, running=CALIBRATION_RUNNING,
                result=score.for_requirement(requirement),
                judged=sorted({*judged, requirement.name}),
                judged_at=json.dumps(judged_at, sort_keys=True),
            )
        judged.add(requirement.name)
        logger.info(
            "Knowledge review calibration %s judged requirement %s while its other probes go "
            "on being asked: all %d of its probes are closed",
            fqn, requirement.name, len(mine),
        )


async def _close_set(
    repo: Neo4jRepository, fqn: str, row: Mapping[str, Any], probes: Sequence[Mapping[str, Any]],
    moment: datetime,
) -> bool:
    """Read the whole score once and close the set — the last probe closed (KR-18). Per-requirement
    numbers were only ever a mid-run reading of this same score."""
    score = score_calibration(probes, change_share=float(row["change_share"]))
    async with repo.write_transaction() as tx:
        done = await tx.query(
            CLOSE_CALIBRATION_CYPHER, fqn=fqn, result=score.as_properties(),
            running=CALIBRATION_RUNNING, done=CALIBRATION_DONE, now=_iso(moment),
        )
    if not done:
        return False
    logger.info(
        "Knowledge review calibration %s closed: %d of %d replaced named, %d of %d unreplaced "
        "claimed, %d unanswered; precision of «replaced» at least %s; code task: %d of %d "
        "outdated marked, %d of %d holding marked (%s per 100); of %d twins asked with a diff and "
        "without, %d marked only with it and %d only without it (%s per 100 split), %d without a "
        "diff staged; fixtures: %d of %d holding marked, %d of %d grown marked, %d of %d renamed "
        "marked, %d closed unmet at the checkout",
        fqn, score.named, score.replaced, score.claimed, score.unreplaced, score.unanswered,
        "not measurable" if score.precision_lower is None else f"{score.precision_lower:.4f}",
        score.code_marked, score.code_outdated, score.code_wrong, score.code_holds,
        "not measurable" if score.wrong_marks_per_100 is None else f"{score.wrong_marks_per_100:.1f}",
        score.diff_pairs, score.diff_pairs_split, score.diff_pairs_hidden,
        _per_100_words(diff_split_per_100(score.diff_pairs_split, score.diff_pairs_hidden, score.diff_pairs)),
        score.diff_unshown, score.fixture_wrong, score.fixture_holds, score.fixture_grown_marked,
        score.fixture_grown, score.fixture_outdated_marked, score.fixture_outdated, score.fixture_unmet,
    )
    return True


def _per_100_words(value: float | None) -> str:
    return "not measurable" if value is None else f"{value:.1f}"


async def rescore_calibrations(repo: Neo4jRepository) -> list[str]:
    """Score every closed set scored by an older form (`SCORE_FORM`) again from its own probes.

    What it does NOT do: change what a set measured. The probes are the answers the set closed with;
    only what is counted from them moves. A set whose probes no longer give the number of answers it
    closed with — a probe deleted or re-answered since — keeps the score it closed with, and the log
    says so: a score written over answers that are not the ones measured would be a new measurement
    under the old one's date.
    """
    rows = await repo.query(
        SCORED_BEFORE_CYPHER, done=CALIBRATION_DONE, form=SCORE_FORM, natural=NATURAL_CHANGE_SHARE,
    )
    rescored: list[str] = []
    for row in rows:
        fqn = str(row["fqn"])
        score = score_calibration(
            await repo.query(PROBES_CYPHER, fqn=fqn), change_share=float(row["change_share"]),
        )
        written = await repo.query(
            RESCORE_CYPHER, fqn=fqn, done=CALIBRATION_DONE, answered=score.answered,
            result=score.as_properties(),
        )
        if not written:
            logger.warning(
                "Knowledge review calibration %s keeps the score it closed with: its probes now give %d "
                "answers, it closed with %d", fqn, score.answered, int(row["answered"]),
            )
            continue
        rescored.append(fqn)
        logger.info(
            "Knowledge review calibration %s scored again by form %s: of %d twins asked with a diff and "
            "without, %d marked only with it and %d only without it", fqn, SCORE_FORM,
            score.diff_pairs, score.diff_pairs_split, score.diff_pairs_hidden,
        )
    return rescored


# --- where each project stands ------------------------------------------------------------------


@dataclass(frozen=True)
class LiveReviewer:
    """Who answers a project's live queue now (R-KR-20)."""

    prompt_identity: str = ""
    model: str = ""


#: Why a drawn set's probes wait: a measurement counts only for the reviewer it was made with, and
#: one whose prompt is unnamed can never be matched — answering the probes would spend the slot on
#: a number that opens nothing.
UNNAMED_REVIEWER_REASON = (
    "the host worker does not say which prompt it answers with, so the probes wait for a reviewer "
    "a measurement can be matched to — restart the worker"
)


def measurable_now(reviewer: LiveReviewer) -> bool:
    """Whether a measurement made now could count: the reviewer answering the project names its
    prompt. The one rule for both the dispatch (`due_calibration_probes`) and the panel's reason."""
    return bool(reviewer.prompt_identity)


async def live_reviewers(
    repo: Neo4jRepository, *, now: datetime | None = None,
) -> dict[str, LiveReviewer]:
    """The reviewer of each project's latest live answer inside the health window."""
    moment = now or datetime.now(UTC)
    rows = await repo.query(
        LIVE_REVIEWER_CYPHER, answered=REQUEST_ANSWERED, since=_iso(moment - HEALTH_WINDOW),
    )
    return {
        str(row["project_id"]): LiveReviewer(
            prompt_identity=str(row["prompt_identity"] or ""),
            model=reviewer_model(str(m) for m in row["first_answered_by"] or []),
        )
        for row in rows
    }


def _number(cal: Mapping[str, Any], name: str) -> float | None:
    """A number the set recorded, or None — a set that never wrote it is unknown, never zero."""
    value = cal.get(name)
    return float(value) if isinstance(value, (int, float)) else None


def _standing(cal: Mapping[str, Any], probes: int, answered: int) -> CalibrationStanding:
    holds, wrong = int(cal.get("code_holds") or 0), int(cal.get("code_wrong") or 0)
    with_diff, wrong_with_diff = int(cal.get("code_holds_with_diff") or 0), int(cal.get("code_wrong_with_diff") or 0)
    hidden = cal.get("diff_pairs_hidden")
    pool = cal.get("holds_pool")
    return CalibrationStanding(
        state=str(cal.get("state") or ""), reason=str(cal.get("reason") or ""),
        probes=int(cal.get("probes") or probes), answered=int(cal.get("answered") or answered),
        unanswered=int(cal.get("unanswered") or 0), replaced=int(cal.get("replaced") or 0),
        named=int(cal.get("named") or 0), named_other=int(cal.get("named_other") or 0),
        unreplaced=int(cal.get("unreplaced") or 0), claimed=int(cal.get("claimed") or 0),
        change_share=float(cal.get("change_share") or 0.0), tpr_lower=_number(cal, "tpr_lower"),
        fpr_upper=_number(cal, "fpr_upper"), precision_lower=_number(cal, "precision_lower"),
        prompt_identity=str(cal.get("prompt_identity") or ""), model=str(cal.get("model") or ""),
        finished_at=str(cal.get("finished_at") or ""), code_outdated=int(cal.get("code_outdated") or 0),
        code_marked=int(cal.get("code_marked") or 0), code_holds=holds, code_wrong=wrong,
        wrong_marks_per_100=wrong_marks_per_100(wrong, holds), wrong_marks_upper=wrong_marks_upper(wrong, holds),
        code_hit_lower=_number(cal, "code_hit_lower"), code_holds_drawn=str(cal.get("code_holds_drawn") or ""),
        code_holds_with_diff=with_diff, code_wrong_with_diff=wrong_with_diff,
        diff_pairs=int(cal.get("diff_pairs") or 0), diff_pairs_split=int(cal.get("diff_pairs_split") or 0),
        # Absent on a set scored before that side was counted: unknown, never 0 — the settle pass
        # scores such a set again from its probes (`rescore_calibrations`).
        diff_pairs_hidden=int(hidden) if isinstance(hidden, int) else None,
        diff_unshown=int(cal.get("diff_unshown") or 0), shape=str(cal.get("shape") or ""),
        holds_pool=int(pool) if isinstance(pool, int) else None, holds_pool_at=str(cal.get("holds_pool_at") or ""),
        fqn=str(cal.get("fqn") or ""), drawn_code_holds=int(cal.get("drawn_code_holds") or 0),
        requested_by=str(cal.get("requested_by") or ""), requested_at=str(cal.get("requested_at") or ""),
        fixture_holds=int(cal.get("fixture_holds") or 0), fixture_wrong=int(cal.get("fixture_wrong") or 0),
        fixture_grown=int(cal.get("fixture_grown") or 0),
        fixture_grown_marked=int(cal.get("fixture_grown_marked") or 0),
        fixture_outdated=int(cal.get("fixture_outdated") or 0),
        fixture_outdated_marked=int(cal.get("fixture_outdated_marked") or 0),
        fixture_unmet=int(cal.get("fixture_unmet") or 0), drawn_fixtures=int(cal.get("drawn_fixtures") or 0),
        carried=int(cal.get("carried") or 0), carried_from=str(cal.get("carried_from") or ""),
        prompt_parts=_string_map(cal.get("prompt_parts")),
    )


async def calibration_standings(repo: Neo4jRepository) -> dict[str, CalibrationStanding]:
    """Each project's measurement that speaks now: a running one, else the latest finished, else
    the record that there is nothing to measure."""
    rows = await repo.query(STANDINGS_CYPHER, answered=REQUEST_ANSWERED)
    rank = {CALIBRATION_RUNNING: 2, CALIBRATION_DONE: 1, CALIBRATION_NO_SET: 0}
    best: dict[str, tuple[tuple[int, str], CalibrationStanding]] = {}
    for row in rows:
        cal = dict(row["cal"])
        state = str(cal.get("state") or "")
        if state not in rank:
            continue
        key = (rank[state], str(cal.get("finished_at") or cal.get("created_at") or ""))
        project = str(cal.get("project_id") or "")
        if project not in best or key > best[project][0]:
            best[project] = (key, _standing(cal, int(row["probes"]), int(row["answered"])))
    return {project: standing for project, (_, standing) in best.items()}


async def project_calibrations(
    repo: Neo4jRepository, project_id: str, *, now: datetime | None = None,
) -> tuple[list[CalibrationStanding], LiveReviewer]:
    """Each reviewer's latest finished measurement on ``project_id``, newest first, and the reviewer
    answering its live queue now — what a project chooses its reviewer by (R-KR-39).

    A reviewer is the prompt and the model together: a measurement of one says nothing about the
    other, so each pair keeps its own latest, and the reader decides which of them counts.
    """
    measured: dict[tuple[str, str], CalibrationStanding] = {}
    for row in await repo.query(PROJECT_CALIBRATIONS_CYPHER, pid=project_id, done=CALIBRATION_DONE):
        cal = dict(row["cal"])
        standing = _standing(cal, int(cal.get("probes") or 0), int(cal.get("answered") or 0))
        measured.setdefault((standing.prompt_identity, standing.model), standing)
    reviewer = (await live_reviewers(repo, now=now)).get(project_id, LiveReviewer())
    return list(measured.values()), reviewer


async def attach_calibrations(
    repo: Neo4jRepository, healths: Sequence[ProjectReviewHealth], *, now: datetime | None = None,
) -> list[ProjectReviewHealth]:
    """``healths`` with each project's measurement beside the reviewer answering it now — and, for a
    drawn set the dispatch holds back, the reason it waits."""
    standings = await calibration_standings(repo)
    reviewers = await live_reviewers(repo, now=now)
    attached = []
    for health in healths:
        reviewer = reviewers.get(health.project_id, LiveReviewer())
        standing = replace(
            standings.get(health.project_id, CalibrationStanding()),
            live_prompt_identity=reviewer.prompt_identity, live_model=reviewer.model,
        )
        if standing.state == CALIBRATION_RUNNING and not measurable_now(reviewer):
            standing = replace(standing, reason=UNNAMED_REVIEWER_REASON)
        attached.append(replace(health, calibration=standing))
    return attached


def _answered_by_unchanged_parts(
    parts: Sequence[str], old_parts: Mapping[str, str], new_parts: Mapping[str, str], *,
    model: str, by: Sequence[str],
) -> bool:
    """Whether an answer survives a prompt change (KR-18): every part that answered it is the SAME
    part now, and the answer is the model the new set is measured for.

    A probe answered before parts were recorded carries nothing — the safe side: the alternative
    would carry an answer across a change nobody can prove did not touch it.
    """
    if not parts or not model or reviewer_model(by) != model:
        return False
    return all(
        old_parts.get(str(part)) and old_parts.get(str(part)) == new_parts.get(str(part))
        for part in parts
    )


@dataclass(frozen=True)
class _PartCarry:
    """What a draw under a changed prompt stands on (KR-18): the set being reused, the reviewer
    answering now, and the parts the new set is measured with."""

    project_id: str
    calibration_id: str
    calibration_fqn: str
    stamp: str
    standing: CalibrationStanding
    reviewer: LiveReviewer
    new_parts: Mapping[str, str]


@dataclass(frozen=True)
class _Vouchers:
    """What still vouches for the texts a finished set read: the entries it still hands over, and the
    content hashes of its fixtures (KR-18)."""

    carries: Mapping[str, object]
    fixture_hashes: Mapping[str, str]


async def _reusable_probes(repo: Neo4jRepository, fqn: str) -> list[dict[str, Any]]:
    """The finished set's answered probes — the questions a new set reuses (KR-18).

    Only answered probes are questions a new set can carry or ask again: one closed unasked (its
    fixture's facts were not at the checkout, a pair set aside by review) is no question at all.
    """
    old = [dict(row["probe"]) for row in await repo.query(OLD_PROBES_CYPHER, fqn=fqn)]
    return [
        probe for probe in old
        if str(probe.get("cause") or "") != CAUSE_OPEN_FORM_PROBE
        and str(probe.get("status") or "") == REQUEST_ANSWERED
    ]


async def _vouchers(repo: Neo4jRepository, fqn: str, old: Sequence[Mapping[str, Any]]) -> _Vouchers:
    """Read what still vouches for the finished set's texts (KR-18)."""
    carries = {
        str(row["fqn"]): row for row in await repo.query(
            CARRIED_CYPHER, src=fqn, answered=REQUEST_ANSWERED, fixture_kinds=[], uid="",
        )
    }
    fixture_entries = sorted(
        {str(probe["entry_fqn"]) for probe in old if str(probe["kind"]) in FIXTURE_PROBE_KINDS}
    )
    fixture_hashes = {
        str(row["fqn"]): str(row["hash"]) for row in await repo.query(
            FIXTURE_HASHES_CYPHER, fqns=fixture_entries,
        )
    } if fixture_entries else {}
    return _Vouchers(carries=carries, fixture_hashes=fixture_hashes)


def _reused_definition(carry: _PartCarry, number: int, probe: Mapping[str, Any]) -> dict[str, Any]:
    """The new set's probe, asked with the same text the finished set asked (KR-18)."""
    return {
        "fqn": f"{carry.project_id}::claim-review-probe/{carry.calibration_id}/{number}",
        "entry": str(probe["entry_fqn"]), "entry_hash": str(probe.get("entry_hash") or ""),
        "other": str(probe.get("other_entry_fqn") or ""),
        "line_fqn": str(probe.get("line_fqn") or ""),
        "incarnation": str(probe.get("incarnation") or "1"), "kind": str(probe["kind"]),
        "expected": list(probe.get("expected") or []),
        "partners": list(probe.get("partners") or []),
        "task": str(probe.get("task") or KNOWLEDGE_REVIEW_TASK_CODE),
        "reasons": list(probe.get("reasons") or []),
        "diff_before": str(probe.get("diff_before") or ""),
    }


def _carried_through(carry: _PartCarry, probe: Mapping[str, Any], vouchers: _Vouchers) -> bool:
    """Whether an old answer survives the prompt change (KR-18): its text holds, and every part that
    answered it is the same part now, under the model the new set is measured for."""
    unchanged = (
        vouchers.fixture_hashes.get(str(probe["entry_fqn"])) == str(probe.get("entry_hash") or "")
        if str(probe["kind"]) in FIXTURE_PROBE_KINDS
        else str(probe["fqn"]) in vouchers.carries
    )
    return unchanged and _answered_by_unchanged_parts(
        [str(part) for part in probe.get("answered_by_part") or []],
        carry.standing.prompt_parts, carry.new_parts, model=carry.reviewer.model,
        by=list(probe.get("first_answered_by") or probe.get("answered_by") or []),
    )


async def _part_carried_set(
    repo: Neo4jRepository, project_id: str, moment: datetime, standing: CalibrationStanding,
    reviewer: LiveReviewer,
) -> BuildReport | None:
    """A new set under a changed prompt that reuses the finished set's questions (KR-18).

    The probes are the same — a prompt change does not change which entries and fixtures the base
    offers — so nothing is drawn again. Every answer whose parts did not move, and whose model is the
    one the new set is measured for, is carried; the answers of the moved parts are left pending and
    asked again. None when the finished set holds no probe to reuse: the caller draws afresh.
    """
    old = await _reusable_probes(repo, standing.fqn)
    if not old:
        return None
    calibration_id = _calibration_id(moment)
    carry = _PartCarry(
        project_id=project_id, calibration_id=calibration_id, stamp=_iso(moment),
        calibration_fqn=f"{project_id}::knowledge-review-calibration/{calibration_id}",
        standing=standing, reviewer=reviewer, new_parts=knowledge_review_prompt_parts(),
    )
    vouchers = await _vouchers(repo, standing.fqn, old)
    definitions = [_reused_definition(carry, number, probe) for number, probe in enumerate(old)]
    carried_rows = [
        {"from": str(probe["fqn"]), "fqn": definition["fqn"]}
        for probe, definition in zip(old, definitions, strict=False)
        if _carried_through(carry, probe, vouchers)
    ]
    kinds, code_kinds = await _write_part_carried(repo, carry, definitions, carried_rows)
    return BuildReport(
        project_id=project_id, built=True, calibration_fqn=carry.calibration_fqn,
        probes=len(definitions), replaced=kinds[PROBE_REPLACED], judged=kinds[PROBE_UNREPLACED_JUDGED],
        code_outdated=kinds[PROBE_CODE_OUTDATED], code_holds=kinds[PROBE_CODE_HOLDS],
        fixtures=_fixtures_drawn(code_kinds), carried=len(carried_rows),
    )


async def _write_part_carried(
    repo: Neo4jRepository, carry: _PartCarry, definitions: Sequence[Mapping[str, Any]],
    carried_rows: Sequence[Mapping[str, str]],
) -> tuple[Counter[str], Counter[str]]:
    """Write the reused set and its carried answers; answer with the counters its report states."""
    kinds = Counter(str(row["kind"]) for row in definitions)
    code_kinds = Counter(row["kind"] for row in definitions if row["kind"] in CODE_PROBE_KINDS)
    live, declared, change_share = await _change_share(repo, carry.project_id)
    async with repo.write_transaction(CALIBRATION_LABEL, PROBE_LABEL) as tx:
        await tx.query(
            BUILD_CYPHER, fqn=carry.calibration_fqn, pid=carry.project_id, running=CALIBRATION_RUNNING,
            now=carry.stamp, change_share=change_share, live=live, declared=declared,
            probes=definitions, replaced=kinds[PROBE_REPLACED], judged=kinds[PROBE_UNREPLACED_JUDGED],
            code_outdated=kinds[PROBE_CODE_OUTDATED], code_holds=kinds[PROBE_CODE_HOLDS],
            with_diff=kinds[PROBE_CODE_HOLDS_WITH_DIFF], pending=REQUEST_PENDING,
            code_holds_drawn=CODE_HOLDS_DERIVED_FROM_CODE, shape=CALIBRATION_SHAPE,
            fixtures_drawn=_fixtures_drawn(code_kinds), carried=len(carried_rows),
            carried_from=carry.standing.fqn, prompt_parts=_parts_json(), judged_at="{}",
        )
        if carried_rows:
            await tx.query(
                CARRY_ANSWER_CYPHER, rows=carried_rows, fqn=carry.calibration_fqn,
                prompt=carry.reviewer.prompt_identity,
            )
    logger.info(
        "Knowledge review calibration %s drawn under a changed prompt: %d probes reused, %d answers "
        "carried from %s, the rest asked again (parts now %s)",
        carry.calibration_fqn, len(definitions), len(carried_rows), carry.standing.fqn,
        sorted(carry.new_parts),
    )
    return kinds, code_kinds


async def ensure_calibrations(
    repo: Neo4jRepository, *, now: datetime | None = None, project_ids: Collection[str] | None = None,
) -> list[BuildReport]:
    """Draw a set for every project whose live reviewer has no measurement, or say why none can be.

    A project with a running calibration waits for it — and one drawn before the code task was
    measured gets its code probes first (`add_code_probes`). A finished one counts for the reviewer it
    was made with — unless it is of an older form and the base can draw the new one
    (`_code_task_redraw`): then its fixtures are asked under the same reviewer and the rest of its
    answers carried (`build_calibration` with ``carry_from``). A set drawn while the reviewer does not name its
    prompt is kept and its probes wait: the dispatch takes them once the reviewer names one
    (`measurable_now`). A project with nothing to measure is drawn again every time — a declaration
    written since makes a set — and its record says so again, not twice.
    """
    moment = now or datetime.now(UTC)
    reports = [
        report for report in await add_code_probes(repo, now=moment)
        if project_ids is None or report.project_id in project_ids
    ]
    standings = await calibration_standings(repo)
    for project_id, reviewer in sorted((await live_reviewers(repo, now=moment)).items()):
        if project_ids is not None and project_id not in project_ids:
            continue
        report = await _draw_for_project(repo, project_id, reviewer, standings.get(project_id), moment)
        if report is not None:
            reports.append(report)
    return reports


async def _draw_for_project(
    repo: Neo4jRepository, project_id: str, reviewer: LiveReviewer,
    standing: CalibrationStanding | None, moment: datetime,
) -> BuildReport | None:
    """What a project's next measurement is (KR-18): a redraw, a part carry, a fresh draw — or
    nothing while its set runs, or while the set of its reviewer stands (`ensure_calibrations`)."""
    if standing is None or standing.state not in (CALIBRATION_RUNNING, CALIBRATION_DONE):
        return await build_calibration(repo, project_id, now=moment)
    if standing.state == CALIBRATION_RUNNING:
        return None
    if (standing.prompt_identity, standing.model) == (reviewer.prompt_identity, reviewer.model):
        code = await _code_task_redraw(repo, project_id, standing, now=moment)
        if code is None:
            return None
        return await build_calibration(
            repo, project_id, now=moment, code=code, carry_from=standing.fqn,
        )
    if standing.model and standing.model == reviewer.model and standing.prompt_parts and standing.fqn:
        # A prompt part moved (KR-18): the same questions are asked again only where they must be.
        carried = await _part_carried_set(repo, project_id, moment, standing, reviewer)
        if carried is not None:
            return carried
    return await build_calibration(repo, project_id, now=moment)


async def _code_task_redraw(
    repo: Neo4jRepository, project_id: str, standing: CalibrationStanding, *, now: datetime,
) -> list[dict[str, Any]] | None:
    """The fixtures of a set drawn again under the same reviewer (KC-2.36), or None — the measurement
    stands. The rest of the finished set is carried, not asked (`build_calibration` ``carry_from``).

    Drawn again only for a set of a form older than `CALIBRATION_SHAPE`. A set of this form stands
    even when it could not judge: its fixtures were drawn by this very rule, and a draw that came short
    — fixtures the checkout closed, answers the reviewer refused — would come short again, each time
    costing the slot. And only when the draw finds `CODE_HOLDS_TO_DRAW` fixtures that hold and as many
    «grown», and `CONTROL_TO_DRAW` renamed ones; how many it found that hold is kept on the measurement
    (`holds_pool`), so the panel can say how far the base is.
    """
    if standing.shape == CALIBRATION_SHAPE:
        return None
    calibration_id = _calibration_id(now)
    code = await fixture_probes(repo, project_id, calibration_id)
    kinds = Counter(probe["kind"] for probe in code)
    if standing.fqn:
        await repo.query(HOLDS_POOL_CYPHER, fqn=standing.fqn, holds=kinds[PROBE_FIXTURE_HOLDS], now=_iso(now))
    if (
        min(kinds[PROBE_FIXTURE_HOLDS], kinds[PROBE_FIXTURE_GROWN]) < CODE_HOLDS_TO_DRAW
        or kinds[PROBE_FIXTURE_OUTDATED] < CONTROL_TO_DRAW
    ):
        return None
    for number, probe in enumerate(code):
        probe["fqn"] = f"{project_id}::claim-review-probe/{calibration_id}/fixture-{number}"
    logger.info(
        "Knowledge review calibration of %s drawn again under the same reviewer: its form %s is older "
        "than %s; %d fixtures holding, %d grown, %d renamed",
        project_id, standing.shape or "unnamed", CALIBRATION_SHAPE, kinds[PROBE_FIXTURE_HOLDS],
        kinds[PROBE_FIXTURE_GROWN], kinds[PROBE_FIXTURE_OUTDATED],
    )
    return code


@dataclass(frozen=True)
class DueCalibration:
    """A calibration whose probes wait for a run, for the dispatch."""

    project_id: str
    calibration_fqn: str
    due: int
    #: Of ``due``, the probes a person asked for (`request_calibration`): taken past a spent budget.
    requested: int = 0


async def due_calibration_probes(
    repo: Neo4jRepository, *, limit: int, now: datetime | None = None,
) -> list[DueCalibration]:
    """Every calibration whose probes wait for a run — of the projects whose reviewer can be measured
    now (`measurable_now`); the rest wait, and say why."""
    moment = now or datetime.now(UTC)
    measurable = sorted(
        project for project, reviewer in (await live_reviewers(repo, now=moment)).items()
        if measurable_now(reviewer)
    )
    rows = await repo.query(
        DUE_PROBES_CYPHER, pending=REQUEST_PENDING, leased=REQUEST_LEASED, now=_iso(moment),
        limit=limit, measurable=measurable,
    )
    return [
        DueCalibration(
            project_id=str(r["project_id"]), calibration_fqn=str(r["calibration_fqn"]), due=int(r["due"]),
            requested=int(r["requested"]),
        )
        for r in rows
    ]


@dataclass(frozen=True)
class CalibrationRequest:
    """What a person's ask for the project's measurement now reached (R-KR-53)."""

    #: The running set asked for; "" — the project has none, and nothing was asked.
    calibration_fqn: str = ""
    #: Its probes still waiting, now taken outside the daily budget.
    probes: int = 0
    #: The first asker and when, kept whoever asks again.
    requested_by: str = ""
    requested_at: str = ""


async def request_calibration(
    repo: Neo4jRepository, *, project_id: str, requested_by: str, now: datetime | None = None,
) -> CalibrationRequest:
    """A person asks for the project's running set to be answered now — outside the daily budget,
    like the reviews of R-KR-53 (`claim_review_queue.request_claim_reviews`).

    What it does not do: draw a set, or give one more than its one slot. A project with no running
    set gets an empty answer and nothing is drawn — a set is drawn by `ensure_calibrations`, not by an
    ask. A set's run still takes one slot at a time (`KnowledgeReviewDispatchWorkflow`), so an ask
    removes the wait for the next UTC day and nothing else. Nor does it make an unnamed reviewer
    measurable: its probes still wait for `measurable_now`, and the panel says why.

    The probes taken before the ask stay the day's spending; those taken after it do not count
    against the budget (`claim_review_queue.SPENT_CYPHER`). Asking twice keeps the first asker.
    """
    if not requested_by:
        msg = "a request names who asked"
        raise ValueError(msg)
    rows = await repo.query(
        REQUEST_CALIBRATION_CYPHER, pid=project_id, running=CALIBRATION_RUNNING, by=requested_by,
        now=_iso(now or datetime.now(UTC)), pending=REQUEST_PENDING, leased=REQUEST_LEASED,
    )
    if not rows:
        return CalibrationRequest()
    row = rows[0]
    return CalibrationRequest(
        calibration_fqn=str(row["fqn"]), probes=int(row["probes"]),
        requested_by=str(row["requested_by"]), requested_at=str(row["requested_at"]),
    )
