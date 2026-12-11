"""Reading a line's review state back out of its branch overlay.

The writer (`domain/persist.py`) composes nodes; this reads them. Between the two
sits graph-service's `Query` RPC, and three of its properties decide the shape
here.

## Matched by PROPERTY, not by a rebuilt address

`persist` addresses a state node `<scope>::review/state/<incarnation>`, and the
incarnation lives in the address so no reader can forget to compare it. Building
that address in Cypher would be a SECOND implementation of the format — the exact
divergence the address discipline exists to prevent — so this query joins on the
`repo_id` / `branch` / `incarnation` properties the writer puts on the node for
the sweep. The address remains the writer's guarantee; the join is the reader's,
and both read one incarnation from one `:Branch`.

The overlay prefix guard is not decoration. Matching a review-state node by
`repo_id` and `branch` alone leans on `repo_id` being globally unique — true of a
UUID and a property of the DATA, not of the schema. `STARTS WITH` makes the scope
a fact about the query.

## Everything is COALESCEd in the Cypher, not in Python

The Query RPC JSON-encodes non-string values, so a NULL property arrives as the
literal four-character string `"null"` — which a Python `or ""` happily accepts
as content. The mitigation belongs in the query, and that is a rule this project
already paid for once on the export path.

## Absence and failure are different answers, and neither is an empty list

    no state node       never_reviewed()   nobody has run a review on this line
    no line, and the    never_reviewed()   a review is stored ON its line, so a merge
      name is a merge                      request Council has not brought in yet
      request's line                       cannot have one (ADR-181)
    no line, any other  unavailable(why)   not transient: a typo is the likelier story,
      name                                 and "not reviewed" would vouch for a branch
                                           that may not exist
    the read failed     unavailable(why)   we could not tell — `transient` says whether
                                           asking again may answer (a failed read) or
                                           not (undecodable data)
    a node with zeros   reviewed(...)      a run happened and covered nothing

What the merge-request row cannot tell: a number the forge does not have at all — a typo in
"Review a branch" — reads as "not reviewed" too. The graph has no line either way, and only the
forge's listing could tell the two apart; this reader does not ask the forge.

A read that returned an empty findings list on failure would report a broken pipe
as a clean review. That is why every exception below becomes `unavailable` with
the cause, and why "nothing found" is a separate branch rather than a default.

## What is deliberately absent from the answer

`grouping` and `placement` stay `None`. They are per-RUN facts — how the units
were batched, how many findings landed on a line — and nothing stores them, so
reporting a zero would be a measurement nobody took. The tri-state discipline is
the same one `Coverage.rate` follows over an empty denominator.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, QueryRequest
from ai_council_shared.graph_query import query_rows
from ai_council_shared.merge_request_lines import merge_request_number
from ai_council_shared.overlays import branch_overlay_id
from ai_council_shared.severity import Severity

from review_service.domain.dismissal import Dismissal
from review_service.domain.excerpt import decode_excerpt
from review_service.domain.finding import Place, ReviewFinding, Unplaceable
from review_service.domain.persist import (
    StoredResult,
    coverage_answered_by,
    coverage_reasons,
    coverage_rechecked_because,
    mark_awaiting_second_pass,
    restore_results,
)
from review_service.domain.reconcile import Coverage, RuleReach
from review_service.domain.second_pass import UNCONFIRMED_STAMPS
from review_service.domain.state import (
    ReviewedLine,
    ReviewedLines,
    ReviewState,
    StateAnswer,
    listed,
    never_reviewed,
    reviewed,
    unavailable,
    unlistable,
)
from review_service.graph_writer import FINDING_UNITS
from review_service.line_findings import line_findings_match

logger = logging.getLogger(__name__)

#: One round trip: the branch's incarnation and the state node addressed by it.
#:
#: `OPTIONAL MATCH` so a line nobody reviewed comes back as a row of blanks
#: rather than as no row — "the branch exists and has no review state" and "the
#: branch does not exist" are different answers, and a plain MATCH would merge
#: them into one empty result.
#: WHO this line is and WHEN its overlay was computed — the three facts a run
#: must not be TOLD.
#:
#: All three live on the `:Branch` node, and every one of them decides whether a
#: stored verdict may be REUSED:
#:
#:     incarnation       part of the review state's ADDRESS, not a property to
#:                       compare — a recycled branch name addresses a different
#:                       node, so the old line's verdicts are unreachable rather
#:                       than merely unequal (D7)
#:     overlay_sha       the branch commit its overlay was computed from
#:     overlay_base_sha  the base commit it was computed against (AF-66)
#:
#: A caller cannot know any of them: they are graph state, and between a caller's
#: read and the run the sweep may have recomputed the overlay. Being TOLD the
#: watermark is therefore strictly weaker than reading it at the moment the units
#: are grouped, which is the moment it has to be true.
#:
#: `overlay_sha` may legitimately be empty — a branch whose overlay has never been
#: computed. That is reported as-is rather than defaulted: an invented watermark
#: is stable across recomputes, which is exactly the over-REUSE this pair exists
#: to prevent.
READ_LINE_IDENTITY = """
// review:read-line-identity
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id, name: $branch})
RETURN coalesce(b.incarnation, '1') AS incarnation,
       coalesce(b.overlay_sha, '') AS overlay_sha,
       coalesce(b.overlay_base_sha, '') AS overlay_base_sha,
       coalesce(b.is_base, 'false') AS is_base,
       coalesce(b.observed, 'true') AS observed
"""

READ_REVIEW_STATE = """
// review:read-state
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id, name: $branch})
WITH coalesce(b.incarnation, '1') AS inc
OPTIONAL MATCH (s:ReviewState {repo_id: $repo_id, branch: $branch, incarnation: inc})
  WHERE s.project_id STARTS WITH $overlay_prefix
RETURN inc AS incarnation,
       s IS NOT NULL AS reviewed,
       coalesce(s.selected, '') AS selected,
       coalesce(s.reused, '') AS reused,
       coalesce(s.checked, '') AS checked,
       coalesce(s.failed, '') AS failed,
       coalesce(s.waived, '') AS waived,
       coalesce(s.verdict, '') AS verdict,
       coalesce(s.unmeasurable_reason, '') AS unmeasurable_reason,
       coalesce(s.failure_reasons, '') AS failure_reasons,
       coalesce(s.truncated, '') AS truncated,
       coalesce(s.reviewed_sha, '') AS reviewed_sha,
       coalesce(s.reviewed_from_sha, '') AS reviewed_from_sha,
       coalesce(s.merged_in_sha, '') AS merged_in_sha,
       coalesce(s.reviewer_model, '') AS reviewer_model,
       coalesce(s.answered_by, '') AS answered_by,
       coalesce(s.rechecked_because, '') AS rechecked_because,
       s.rules_with AS rules_with,
       s.rules_without AS rules_without,
       s.rules_unknown AS rules_unknown,
       s.rules_entity_unreachable AS rules_entity_unreachable
"""

#: The line's model findings, read as their own query.
#:
#: Kept apart from the state read on purpose. Collecting findings into the same
#: row would make "no findings" and "the state node is missing" one empty list,
#: and this service's whole read side exists to keep those apart. Two answers,
#: two queries, and the caller composes them knowing which is which.
#:
#: `:Finding` is the label, so a review judgement lands in the unified problem
#: feed beside an analyzer's rather than on a surface of its own — `source_kind`
#: is what tells a reader who produced it. The label is not how the line's findings
#: are FOUND: it has no project index, and every read here goes through
#: `line_findings_match`, which seeks them by their address under the line's scope.
READ_REVIEW_FINDINGS = f"""
// review:read-findings
{line_findings_match('f', '$overlay_scope')}
OPTIONAL MATCH (f)-[:DETECTED_IN]->(file:File)
// The PROPERTY first, the edge only as a fallback — and that order is the whole
// fix. `author_finding` stamps the place into `f.file_path` deliberately, saying
// so at the site: 32 516 findings in this graph keep their place there, the
// unified feed reads it, and `prune_overlay` matches on it. Nothing creates a
// `DETECTED_IN` edge for a review finding.
//
// Measured live 2026-09-11: 30 review findings, 0 with that edge, against 8 260
// findings from other producers that have one. Reading the path off the edge
// therefore returned NO place for every one of them, and the screen said "About
// the change as a whole, so it points at no single line" about 21 findings that
// carry a real file and line.
//
// The same choice, for the same reason, was already made one service over:
// `graph_service/domain/context.py` keys native smells by `file_path` because
// the edge is unreliable — ~320 edge-less smells were being dropped that way.
WITH f, coalesce(f.file_path, file.path, '') AS place_path
WITH f, collect({{path: place_path, line: coalesce(f.line, '')}}) AS places
// A person's "not an issue" on this finding of this change (ADR-162). It lives in the
// BASE scope, keyed by the line and the fingerprint, because the finding node does not
// outlive the next run. ONE mark per finding: MERGE without a uniqueness constraint
// can create two when clicks race, and a plain join would then list the finding twice.
OPTIONAL MATCH (d:ReviewDismissal {{project_id: $pid, line_scope: $overlay_scope, fingerprint: f.fingerprint}})
WITH f, places, d ORDER BY d.dismissed_at
WITH f, places, head(collect(d)) AS d
RETURN coalesce(f.rule, '') AS rule,
       coalesce(f.judgement, '') AS judgement,
       coalesce(f.unplaceable, '') AS unplaceable,
       // What the model said ABOUT the judgement. `author_finding` has written
       // all four since it was built; this projection is what was missing, and
       // a field the store holds but the read never asks for is dropped in
       // silence — the shape that let a paged listing omit `content_hash` while
       // every fixture supplied it by hand.
       coalesce(f.severity, '') AS severity,
       coalesce(f.category, '') AS category,
       coalesce(f.violates_fqn, '') AS violates_fqn,
       coalesce(f.violates_name, '') AS violates_name,
       coalesce(f.suggestion, '') AS suggestion,
       coalesce(f.reasoning, '') AS reasoning,
       // WHICH finding this is and WHETHER the second pass checked it — what a
       // publisher acts on: the journal of what a merge request already holds is
       // keyed by the first, the "a person must confirm" question is the second.
       // Written by the run all along; not asked for until 2026-09-23.
       coalesce(f.fingerprint, '') AS fingerprint,
       coalesce(f.second_pass, '') AS second_pass,
       // The reviewer's name for the problem and the code it was placed on
       // (ADR-160). Both absent on a finding stored before they were kept.
       coalesce(f.title, '') AS title,
       coalesce(f.excerpt, '') AS excerpt,
       d IS NOT NULL AS dismissed,
       coalesce(d.dismissed_by, '') AS dismissed_by,
       coalesce(d.dismissed_by_name, '') AS dismissed_by_name,
       coalesce(d.dismissed_at, '') AS dismissed_at,
       [p IN places WHERE p.path <> ''] AS places
ORDER BY rule, judgement
"""

#: The line's marks whose finding this review does not raise (ADR-162).
#:
#: The reviewer stopped raising the finding, or raised it again in other words — a new
#: fingerprint, so an unmarked finding. The second must not pass in silence, which is
#: why these are read at all: the snapshot each mark took is then the only description
#: of what was marked. One mark per fingerprint, for the reason the findings read gives.
READ_UNMATCHED_DISMISSALS = f"""
// review:read-unmatched-dismissals
MATCH (d:ReviewDismissal {{project_id: $pid, line_scope: $overlay_scope}})
WHERE NOT EXISTS {{
  {line_findings_match('f', '$overlay_scope')}AND f.fingerprint = d.fingerprint
}}
WITH d ORDER BY d.dismissed_at
WITH d.fingerprint AS fingerprint, head(collect(d)) AS d
RETURN fingerprint,
       coalesce(d.dismissed_by, '') AS dismissed_by,
       coalesce(d.dismissed_by_name, '') AS dismissed_by_name,
       coalesce(d.dismissed_at, '') AS dismissed_at,
       coalesce(d.title, '') AS title,
       coalesce(d.category, '') AS category,
       coalesce(d.severity, '') AS severity,
       coalesce(d.file_path, '') AS file_path,
       coalesce(d.line, '') AS line
ORDER BY fingerprint
"""


#: The stored per-unit results of one line, as the RECONCILIATION needs them.
#:
#: Separate from `READ_REVIEW_STATE` on purpose. That query answers "was this line
#: reviewed, and how far" — a question about the LINE, for a person. This one
#: answers "what is filed under each path" — a question about UNITS, for
#: `restore_results`, and its rows are consumed by a function that drops anything
#: missing either half. One query serving both would make the reader guess which
#: question it was asked.
#:
#: Joined on the same `repo_id` / `branch` / `incarnation` properties as the state
#: read, and guarded by the overlay prefix for the same reason: matching on
#: `repo_id` alone leans on it being globally unique, which is a property of the
#: DATA and not of the schema.
READ_UNIT_RESULTS = """
// review:read-unit-results
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id, name: $branch})
WITH coalesce(b.incarnation, '1') AS inc
MATCH (u:ReviewUnitResult {repo_id: $repo_id, branch: $branch, incarnation: inc})
  WHERE u.project_id STARTS WITH $overlay_prefix
RETURN coalesce(u.path, '') AS path,
       coalesce(u.fingerprint, '') AS fingerprint,
       coalesce(u.operation, '') AS operation,
       coalesce(u.outcome, '') AS outcome,
       coalesce(u.answered_as, '') AS answered_as
ORDER BY path
"""

#: The units of one line whose stored verdict is NOT final: they raised a finding the second
#: pass never confirmed (ADR-170), so reusing them would keep that finding unconfirmed until its
#: file changes — which is what a PROJ-10387 finding did through a whole re-run on 2026-09-27.
#:
#: Which stamps count is `UNCONFIRMED_STAMPS`, passed in as `$stamps` rather than restated here.
#: A finding a person marked "not an issue" (ADR-162) does not count: a person judged it, and
#: the model is not asked again about what a person already decided. The line's findings are
#: addressed the way `READ_REVIEW_FINDINGS` addresses them, and the marks the way it joins them.
#:
#: Read BESIDE `READ_UNIT_RESULTS` rather than joined into it: joining every unit to every finding
#: by a path inside a newline-separated property costs units x findings string splits, and at ten
#: times the largest measured run that is 2 700 x 5 970.
#:
#: Which units a finding speaks for is `FINDING_UNITS`, the definition the retirement reads too —
#: a unit sent back here must be one the retirement can close. It is also what reaches a finding
#: stored before ADR-156, which carries no `review_units`: the stand held 45 such on 2026-09-27,
#: and a read of `review_units` alone missed every one. An f-string rather than `+` because the
#: constant is imported, and the Query RPC gate reads an f-string's literal parts but not a name
#: bound in another module.
READ_UNITS_AWAITING_SECOND_PASS = f"""
// review:read-units-awaiting-second-pass
{line_findings_match('f', '$overlay_scope')}AND coalesce(f.second_pass, '') IN $stamps
  AND NOT EXISTS {{
    MATCH (d:ReviewDismissal {{project_id: $pid, line_scope: $overlay_scope, fingerprint: f.fingerprint}})
  }}
RETURN {FINDING_UNITS} AS review_units
"""


#: Every line of a project that CARRIES review state, with its findings counted.
#:
#: The population is deliberately the state nodes rather than the branches. On
#: the live install 2 lines carry state against 4943 branches, so walking
#: branches would be 4943 reads to find 2 rows — and the queue's whole job is to
#: be the one read a person makes.
#:
#: `collect(CASE WHEN f IS NULL ...)` rather than `collect(coalesce(f.severity,
#: ''))`: Cypher drops nulls from `collect`, but `coalesce` turns the null of a
#: line with NO findings into `''` FIRST, so the naive form returns `['']` — one
#: ungraded finding on a line that has none. The empty string is a REAL severity
#: here (a finding nobody graded), which is exactly why it cannot double as the
#: absence of a finding.
LIST_REVIEWED_LINES = f"""
// review:list-reviewed-lines
MATCH (s:ReviewState) WHERE s.project_id STARTS WITH $overlay_prefix
{line_findings_match('f', 's.project_id', optional=True)}
// A finding a person marked "not an issue" on this change (ADR-162) does not grade the
// line: the change's page leaves it out of what blocks merging, and the card must agree
// with the page. It is counted apart instead, so the card can say it is there.
WITH s, f, EXISTS {{
  MATCH (d:ReviewDismissal {{project_id: $pid, line_scope: s.project_id}})
  WHERE d.fingerprint = f.fingerprint
}} AS dismissed
WITH s,
     collect(CASE WHEN f IS NULL THEN NULL WHEN dismissed THEN NULL
                  ELSE coalesce(f.severity, '') END) AS severities,
     sum(CASE WHEN f IS NOT NULL AND dismissed THEN 1 ELSE 0 END) AS dismissed_count
RETURN coalesce(s.repo_id, '') AS repo_id,
       coalesce(s.branch, '') AS branch,
       coalesce(s.selected, '') AS selected,
       coalesce(s.reused, '') AS reused,
       coalesce(s.checked, '') AS checked,
       coalesce(s.failed, '') AS failed,
       coalesce(s.waived, '') AS waived,
       coalesce(s.verdict, '') AS verdict,
       coalesce(s.unmeasurable_reason, '') AS unmeasurable_reason,
       coalesce(s.failure_reasons, '') AS failure_reasons,
       coalesce(s.updated_at, '') AS updated_at,
       coalesce(s.reviewed_sha, '') AS reviewed_sha,
       coalesce(s.reviewed_from_sha, '') AS reviewed_from_sha,
       coalesce(s.merged_in_sha, '') AS merged_in_sha,
       coalesce(s.reviewer_model, '') AS reviewer_model,
       coalesce(s.answered_by, '') AS answered_by,
       coalesce(s.rechecked_because, '') AS rechecked_because,
       s.rules_with AS rules_with,
       s.rules_without AS rules_without,
       s.rules_unknown AS rules_unknown,
       s.rules_entity_unreachable AS rules_entity_unreachable,
       severities AS severities,
       dismissed_count AS dismissed_count
ORDER BY branch
"""

#: How many lines of development EXIST — the denominator the listing is a subset
#: of.
#:
#: `active` only, and that is a decision rather than a leftover filter: a merged
#: or deleted branch is a line that has finished, and counting it would inflate
#: the denominator with work nobody can review any more. An absent `status` reads
#: as active, matching how the branches screen reads the same property.
#:
#: Without this number a queue of one row reads as a project of one branch, which
#: is the opposite of what it means.
COUNT_ACTIVE_LINES = """
// review:count-active-lines
MATCH (b:Branch {project_id: $project_id})
WHERE coalesce(b.status, 'active') = 'active'
RETURN count(b) AS total
"""


def _name_of(row: dict) -> str:
    """The violated rule's name as stored on the finding (defect b23c7fb8); "" when none."""
    return str(row.get("violates_name") or "")


def _wire_text(raw: object) -> str:
    """A stored value as plain text; NULL as the empty string.

    The rows arrive in their JSON types (ADR-218), and graph-service renders a Neo4j `datetime`
    as its ISO text, so `updated_at` is `2026-09-02T06:37:50.672000000+00:00` with nothing around
    it. (Until ADR-218 every non-string crossed as its JSON text, quotes included, and this took
    them off — measured on the live install 2026-09-02, on the first call to the queue route.)
    """
    return str(raw or "").strip()


def _flag(raw: object) -> bool:
    """A boolean the projection returns: a Cypher boolean, or a property stored as "true"/"false".

    Decoded by comparison, never by truthiness — "false" is a non-empty string.
    """
    return raw is not None and str(raw).strip().lower() == "true"


def _severity_histogram(raw: object) -> dict[str, int]:
    """Findings per severity, from the list the listing collected.

    The value arrives as the list the query collected (ADR-218). Anything else is an
    empty histogram with a warning, not a refusal (below).

    The EMPTY STRING is a legitimate key — a finding nobody graded — so it can
    never double as "no finding". That is why the query filters nulls rather
    than coalescing them: `coalesce` would turn the ABSENCE of a finding into an
    ungraded one, and a clean line would report a finding it does not have.

    A value that is not a list is an empty histogram rather than a refusal: the caller is
    already holding a readable coverage row, and refusing the whole queue over
    one malformed collection would hide the lines that ARE readable.
    """
    if raw is None:
        return {}
    if not isinstance(raw, list):
        logger.warning("a line's severities are not a list: %r", raw)
        return {}
    counts: dict[str, int] = {}
    for item in raw:
        key = "" if item is None else str(item)
        counts[key] = counts.get(key, 0) + 1
    return counts


def mark_from_row(row: dict[str, Any]) -> Dismissal:
    """A stored "not an issue" mark, from a row that projects all of it (ADR-162).

    ONE decoder for the two queries that return a whole mark — the write answering
    what it stored (`dismissals.DISMISS_FINDING`) and the read of marks whose finding
    is not raised — so the two cannot come to disagree about what a mark is.

    ``dismissed_at`` is a Neo4j datetime, which arrives as its ISO text. The severity and
    line are read the way a finding's are:
    an unknown grade is absence, never the lowest grade.
    """
    return Dismissal(
        fingerprint=str(row.get("fingerprint") or ""),
        dismissed_by=str(row.get("dismissed_by") or ""),
        dismissed_by_name=str(row.get("dismissed_by_name") or ""),
        dismissed_at=_wire_text(row.get("dismissed_at")),
        title=str(row.get("title") or ""),
        category=str(row.get("category") or ""),
        severity=_severity(row.get("severity")),
        file_path=str(row.get("file_path") or ""),
        line=_line(row.get("line")),
    )


def _marked_count(raw: object) -> int:
    """How many findings of a queue row are marked "not an issue".

    Summed by the query, so it is always present; absence is read as none marked
    rather than refused — a queue row is not made unreadable by the one count that
    cannot misreport the line's grade (the grade is computed without the marked).
    """
    text = str(raw or "").strip()
    return int(text) if text.isdigit() else 0


def _rule_reach(row: dict[str, Any]) -> RuleReach | None:
    """What the run had rules to judge against, or ``None`` when it did not say.

    Deliberately NOT `coalesce(..., '')` in the projection above, unlike every
    counter beside it: those coerce a missing property to an empty string and
    then REFUSE it, because a state node without them is not a state node. This
    triple is different — a node written before the field existed legitimately
    lacks it, and that is an answer ("not recorded"), not a broken node.

    All three or none. Two of three is a partial write, and computing the third
    would invent a measurement; there is no honest value to supply, so the whole
    reach reads as unrecorded and the reader is told nothing rather than
    something made up.

    **The fourth number is read separately and does NOT join that rule**, because
    it answers a different question and arrived later. A node written before
    `rules_entity_unreachable` existed carries a complete, honest three — refusing
    the whole reach for a field that could not have been written would retire
    every stored run at once. Absent there reads as `0`, and the docstring of
    `RuleReach` says why that is the safe direction: it under-reports how much of
    the rulebook was unreachable, and this number's entire job is to stop a run
    OVERSTATING what its rules covered.
    """
    raw = [row.get("rules_with"), row.get("rules_without"), row.get("rules_unknown")]
    if any(v is None or str(v).strip() == "" for v in raw):
        return None
    try:
        with_rules, without_rules, unknown = (int(str(v).strip()) for v in raw)
    except ValueError:
        # Unparseable is UNKNOWN, never zero: a zero here would report "no rule
        # applied to anything" about a node whose numbers we failed to read.
        return None
    unreachable = row.get("rules_entity_unreachable")
    try:
        could_not_bind = (
            0 if unreachable is None or str(unreachable).strip() == ""
            else int(str(unreachable).strip())
        )
    except ValueError:
        could_not_bind = 0
    return RuleReach(
        with_rules=with_rules, without_rules=without_rules, unknown=unknown,
        entity_rules_could_not_bind=could_not_bind,
    )


def _count(row: dict[str, Any], key: str) -> int:
    """One stored counter, or a refusal.

    Counters are stored as STRINGS (every graph property is), so a value that
    cannot be read as an integer means the node is not what this reader thinks it
    is. Coercing it to zero would report "covered nothing" about a run whose
    numbers we failed to parse — a claim, where the truth is an unreadable node.
    """
    value = row.get(key)
    raw = "" if value is None else str(value).strip()
    if not raw:
        raise ValueError(f"the stored review state has no {key}")
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"the stored {key} is not a number: {raw!r}") from exc


def _stored_coverage(row: dict[str, Any]) -> Coverage:
    """A stored run's coverage, as both state reads project it — ONE assembly for both.

    The line read and the queue read used to build it field by field each, and a field added
    to one could be missed by the other with nothing failing. Raises `ValueError` on a node
    that is not what this reader thinks it is; each caller turns that into its own answer.
    """
    return Coverage(
        selected=_count(row, "selected"),
        reused=_count(row, "reused"),
        checked=_count(row, "checked"),
        failed=_count(row, "failed"),
        waived=_count(row, "waived"),
        verdict=str(row.get("verdict") or ""),
        # Read beside the verdict it explains. A stored `unmeasurable` arriving without it
        # would be a refusal to state coverage with no reason — which reads as the OTHER
        # absence, "there was nothing to cover", and means the opposite.
        unmeasurable_reason=str(row.get("unmeasurable_reason") or ""),
        # Decoded, not invented. Until 2026-09-11 this read `{}` unconditionally, and honestly
        # so — the writer stored nothing — so a stored run said "five units were not reviewed"
        # and could not say why. The codec lives beside the WRITER, so the halves cannot drift.
        reasons=coverage_reasons(row),
        # Absent PROPERTIES mean the run did not record what it had to judge against; zeros
        # would mean it recorded that nothing did. Read as a triple or not at all.
        rule_reach=_rule_reach(row),
        # Which commit this is a review OF, and by which model (ADR-160). Empty when not
        # recorded — never filled from the line's current watermark, which moves with every
        # analysis of the branch.
        reviewed_sha=_wire_text(row.get("reviewed_sha")),
        reviewer_model=_wire_text(row.get("reviewer_model")),
        answered_by=coverage_answered_by(row),
        # Where the reviewed change starts and what merged it (ADR-169); empty when not
        # recorded, like the head beside it.
        reviewed_from_sha=_wire_text(row.get("reviewed_from_sha")),
        merged_in_sha=_wire_text(row.get("merged_in_sha")),
        # Why the units not reused were judged instead (ADR-170) — the page's only source.
        rechecked_because=coverage_rechecked_because(row),
    )


@dataclass(frozen=True)
class LineIdentity:
    """The three graph facts a run must READ rather than be told.

    ``incarnation`` defaults to ``"1"`` only on the found path, matching the
    graph's own `coalesce`. The two reasons are never both set, and a caller that
    sees either must not proceed: an identity it could not read is not an
    identity it may invent.
    """

    incarnation: str = ""
    overlay_tip_sha: str = ""
    overlay_base_sha: str = ""
    #: The graph has no such branch. The caller can act on this — push and sweep.
    unknown_reason: str = ""
    #: The graph could not be asked. Nobody's diff is at fault.
    unreadable_reason: str = ""
    #: The line is its repository's base: the analysed graph describes it and every
    #: other line is its difference from it, so it has no change of its own — even
    #: when a leftover overlay from a time another branch was the base still carries
    #: two ends (measured on the stand 2026-09-23). The branch road refuses it first.
    is_base: bool = False
    #: A branch pass has found the line in Council's clone (`:Branch.observed`). False for
    #: a branch the graph holds only by name — knowledge written on it, a task that
    #: registered it — with no commits on record: a branch pass repairs it, not an analysis.
    in_clone: bool = True

    @property
    def known(self) -> bool:
        """Whether the line was placed at all.

        Not `bool(self.incarnation)`: an empty watermark is legitimate on a branch
        whose overlay has never been computed, and reading emptiness as failure
        would refuse a line that is merely new.
        """
        return not self.unknown_reason and not self.unreadable_reason


def _identity_of(row: dict[str, object]) -> LineIdentity:
    """The found line, decoded from :data:`READ_LINE_IDENTITY`'s row.

    ``observed`` is unseen only when it says ``false``: no flag is a branch written before the
    flag existed, which every reader of it takes as seen.
    """
    return LineIdentity(
        incarnation=_wire_text(row.get("incarnation")) or "1",
        overlay_tip_sha=_wire_text(row.get("overlay_sha")),
        overlay_base_sha=_wire_text(row.get("overlay_base_sha")),
        is_base=_flag(row.get("is_base")),
        in_clone=_wire_text(row.get("observed")).strip().lower() != "false",
    )


def _unknown_line(branch: str) -> str:
    """Why the graph has no line *branch*, in the terms of what the line would be.

    A merge request's line (``pull/53258``, ``merge-requests/9`` — ADR-181) is not a branch
    anybody pushed: it is the head of a merge request opened from a fork, which the branch pass
    brings in from the forge's own ref. "Check the name" would send its reader after a typo that
    does not exist, so it names the merge request instead — and the same two causes: opened since
    the last pass, or no longer open.
    """
    number = merge_request_number(branch)
    if number:
        return (
            f"Council's graph knows no line {branch!r} in this repository. It is the head of "
            f"merge request !{number}, opened from a fork, which the branch pass brings in "
            f"from the forge's own ref: one opened since the last branch pass appears once the "
            f"branches are re-read; one the forge no longer lists as open never will"
        )
    return (
        f"Council's graph knows no branch {branch!r} in this "
        f"repository. A branch pushed since the last branch pass appears "
        f"once the branches are re-read; a name the repository does not "
        f"have never will, so check the name"
    )


class GraphReviewStateReader:
    """Reads a line's review state through graph-service.

    Takes a stub rather than building one: the service opens exactly one channel
    for its lifetime (`main`), and a reader that opened its own would be a second
    place deciding the transport deadline — the drift the budgeted-RPC rule
    exists to stop.
    """

    def __init__(self, graph: GraphServiceStub) -> None:
        self._graph = graph

    async def read_line_identity(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> LineIdentity:
        """Who this line is and when its overlay was computed.

        THREE outcomes, and the middle one is why this is not a tuple:

            found         the branch is in the graph; identity travels
            unknown       the graph has no such branch — a local line nobody
                          pushed, or one no sweep has picked up yet
            unreadable    the graph could not be asked

        Collapsing `unknown` into `unreadable` would tell a developer our graph is
        broken when the truth is that their branch has never been swept — a
        different person's afternoon. Collapsing either into a default watermark
        would be worse: an invented watermark is STABLE across recomputes, so
        every unit would look current and reuse verdicts taken from a graph state
        nobody can name.
        """
        request = QueryRequest(
            cypher=READ_LINE_IDENTITY,
            parameters={
                "project_id": project_id,
                "repo_id": repo_id,
                "branch": branch,
            },
            project_id=project_id,
            write=False,
        )
        try:
            # Decoded inside the try: a reply that cannot be read is the same failed read.
            rows = query_rows(await self._graph.query(request))
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            logger.warning(
                "line identity read failed for %s/%s", repo_id, branch,
                exc_info=True,
            )
            return LineIdentity(
                unreadable_reason=(
                    f"the graph could not be asked about {branch}: {exc}"
                ),
            )

        if not rows:
            # Read by a person beside a "Re-read branches and review" button, by the
            # MR sweep's record of a refusal and by API callers — so it names the two
            # causes they can tell apart, in their words rather than the graph's.
            return LineIdentity(unknown_reason=_unknown_line(branch))
        return _identity_of(rows[0])

    async def read(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> StateAnswer:
        scope = branch_overlay_id(project_id, repo_id, branch)
        request = QueryRequest(
            cypher=READ_REVIEW_STATE,
            parameters={
                "project_id": project_id,
                "repo_id": repo_id,
                "branch": branch,
                # The prefix, not the scope itself: an overlay id is the
                # project's id plus a suffix, and equality here would refuse
                # every real node (ADR-087 reaches the same shape).
                "overlay_prefix": f"{project_id}::overlay/",
            },
            project_id=project_id,
            # Explicitly a READ. The default is already false; saying it makes
            # the intent greppable and keeps this call inside the read
            # transaction where Neo4j itself refuses a write.
            write=False,
        )

        try:
            # Decoded inside the try: a reply that cannot be read is the same failed read.
            rows = query_rows(await self._graph.query(request))
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            # Logged with the traceback before it becomes a generic status: the
            # reader downstream sees only the sentence, and an operator needs
            # the cause without opening a second system.
            logger.warning(
                "review state read failed for %s/%s", repo_id, branch,
                exc_info=True,
            )
            return unavailable(
                f"the review state of {branch} could not be read: {exc}",
                transient=True,
            )

        # Each value arrives in its own JSON type (ADR-218): a list as a list, NULL as None.
        if not rows:
            if merge_request_number(branch):
                # A merge request opened after the last branch pass (measured on keycloak
                # 2026-09-28: !53273 read "Review state unavailable" a minute after the pass
                # had listed the forge). Its review would be stored on its line, which Council
                # has not brought in yet, so none exists — "never reviewed" is the fact, and
                # it claims nothing about the change being clean. The blind spot is in the
                # module docstring: a number the forge never had reads the same.
                return never_reviewed()
            # No :Branch node, and the name is not a merge request's. NOT "never
            # reviewed": that would answer about a line the graph has never heard of,
            # and the caller would read it as "this branch is clean".
            return unavailable(
                f"the graph knows no branch {branch!r} in this repository, so "
                f"whether it was reviewed cannot be answered",
                # An answer about the line, not a failed read: asking again repeats it
                # until the branches are re-read or the name is corrected.
                transient=False,
            )

        row = rows[0]
        if str(row.get("reviewed", "")).lower() not in ("true", "1"):
            return never_reviewed()

        try:
            coverage = _stored_coverage(row)
        except ValueError as exc:
            # The stored data itself: a second read decodes the same bytes the same way.
            return unavailable(f"the stored review state is unreadable: {exc}", transient=False)

        # The findings are READ, never defaulted. An empty tuple on a
        # `reviewed` answer says "nothing was raised" — the strongest claim this
        # service makes — so it has to be measured rather than inherited from a
        # dataclass default. A failure here is `unavailable`, not silence.
        try:
            findings = await self._read_findings(scope, project_id=project_id)
        except Exception as exc:  # noqa: BLE001 - one answer for every failure
            logger.warning(
                "review findings read failed for %s/%s", repo_id, branch,
                exc_info=True,
            )
            return unavailable(
                f"the coverage of {branch} was read but its findings were not, "
                f"so 'nothing was raised' cannot be claimed: {exc}",
                transient=True,
            )

        # Read, never defaulted, for the reason the findings are: an empty tuple on a
        # reviewed line claims no mark lost its finding, and a failed read must not
        # make that claim (ADR-162).
        try:
            unmatched = await self._read_unmatched_marks(scope, project_id=project_id)
        except Exception as exc:  # noqa: BLE001 - one answer for every failure
            logger.warning(
                "not-an-issue marks read failed for %s/%s", repo_id, branch,
                exc_info=True,
            )
            return unavailable(
                f"the findings of {branch} were read but the marks people put on them "
                f"were not, so which findings are 'not an issue' cannot be told: {exc}",
                transient=True,
            )

        # `grouping` and `placement` stay absent — see the module docstring.
        return reviewed(ReviewState(
            coverage=coverage, findings=findings, unmatched_dismissals=unmatched,
        ))

    async def read_unit_results(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> dict[str, StoredResult]:
        """What a previous run filed for each path on this line.

        Returns an EMPTY MAP for a line nothing has reviewed, and raises when the
        read fails. Those must not be the same answer: an empty map means "no
        unit has a stored result", which `decide_reuse` correctly reads as "check
        it", while a failure that returned empty would silently re-review a whole
        line and report it as first-time work.

        Rows go through `restore_results` rather than being unpacked here — it
        already drops a row missing either half, and a second implementation of
        that rule beside it is how the two would drift.

        A filed verdict is also asked whether it is FINAL (ADR-170): the units whose
        findings the second pass never confirmed are marked, and `decide_reuse` judges
        them again. That read failing raises too — a verdict that cannot be shown final
        must not be reused, and the caller turns reuse off with the reason.
        """
        response = await self._graph.query(QueryRequest(
            cypher=READ_UNIT_RESULTS,
            parameters={
                "project_id": project_id,
                "repo_id": repo_id,
                "branch": branch,
                "overlay_prefix": f"{project_id}::overlay/",
            },
            project_id=project_id,
            write=False,
        ))
        results = restore_results(query_rows(response))
        if not results:
            # Nothing filed, so nothing whose finality could matter.
            return results
        scope = branch_overlay_id(project_id, repo_id, branch)
        awaiting = await self._graph.query(QueryRequest(
            cypher=READ_UNITS_AWAITING_SECOND_PASS,
            parameters={
                # `pid` because the marks live in the BASE scope (ADR-162).
                "pid": project_id,
                "overlay_scope": scope,
                # A JSON list: the wire map carries strings and graph-service decodes it.
                "stamps": json.dumps(sorted(UNCONFIRMED_STAMPS)),
            },
            project_id=scope,
            write=False,
        ))
        return mark_awaiting_second_pass(results, [
            str(row.get("review_units") or "") for row in query_rows(awaiting)
        ])

    async def list_reviewed_lines(self, project_id: str) -> ReviewedLines:
        """Every line of this project that carries review state, plus how many exist.

        TWO reads, and they answer different questions, so one failing does not
        make the other a lie: the listing says what review knows, the count says
        what it was given the chance to know. A failed count therefore leaves
        `lines_total` as ``None`` — "not measured" — beside a perfectly good
        listing, instead of a zero claiming the project has no branches.

        A line nobody reviewed is ABSENT from the result rather than present with
        blanks. That is the honest shape (the population is the state nodes), and
        it is exactly why the denominator has to travel with it: without one, a
        short list reads as a clean project.
        """
        request = QueryRequest(
            cypher=LIST_REVIEWED_LINES,
            parameters={
                "overlay_prefix": f"{project_id}::overlay/",
                # The marks live in the BASE scope (ADR-162).
                "pid": project_id,
            },
            project_id=project_id,
            write=False,
        )
        try:
            # Decoded inside the try: a reply that cannot be read is the same failed read.
            rows = query_rows(await self._graph.query(request))
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            logger.warning(
                "review queue read failed for %s", project_id, exc_info=True,
            )
            return unlistable(f"the review queue could not be read: {exc}")

        lines: list[ReviewedLine] = []
        for row in rows:
            try:
                coverage = _stored_coverage(row)
            except ValueError as exc:
                # One unreadable row must not silently shorten the queue: a row
                # that vanishes is indistinguishable from a line nobody ever
                # reviewed, which is the inversion this whole read side exists
                # to prevent.
                return unlistable(
                    f"a stored review state is unreadable: {exc}",
                )
            severities = _severity_histogram(row.get("severities"))
            lines.append(
                ReviewedLine(
                    repo_id=str(row.get("repo_id") or ""),
                    branch=str(row.get("branch") or ""),
                    coverage=coverage,
                    finding_count=sum(severities.values()),
                    by_severity=severities,
                    updated_at=_wire_text(row.get("updated_at")),
                    dismissed_count=_marked_count(row.get("dismissed_count")),
                ),
            )

        return listed(tuple(lines), await self._count_active_lines(project_id))

    async def _count_active_lines(self, project_id: str) -> int | None:
        """How many lines exist, or ``None`` when the graph would not say.

        ``None`` rather than ``0``: this number is a DENOMINATOR, and a zero
        denominator beside a non-empty listing is not a small number, it is a
        contradiction. The screen renders the absence rather than dividing by it.
        """
        request = QueryRequest(
            cypher=COUNT_ACTIVE_LINES,
            parameters={"project_id": project_id},
            project_id=project_id,
            write=False,
        )
        try:
            # Decoded inside the try: a reply that cannot be read is the same failed count.
            rows = query_rows(await self._graph.query(request))
        except Exception:  # noqa: BLE001 - the listing survives a failed count
            logger.warning(
                "active line count failed for %s", project_id, exc_info=True,
            )
            return None
        for row in rows:
            raw = str(row.get("total", "")).strip()
            if raw.isdigit():
                return int(raw)
        return None

    async def _read_unmatched_marks(
        self, scope: str, *, project_id: str,
    ) -> tuple[Dismissal, ...]:
        response = await self._graph.query(QueryRequest(
            cypher=READ_UNMATCHED_DISMISSALS,
            parameters={"pid": project_id, "overlay_scope": scope},
            project_id=project_id,
            write=False,
        ))
        return tuple(mark_from_row(row) for row in query_rows(response))

    async def _read_findings(
        self, scope: str, *, project_id: str,
    ) -> tuple[ReviewFinding, ...]:
        response = await self._graph.query(QueryRequest(
            cypher=READ_REVIEW_FINDINGS,
            # `pid` because the marks joined here live in the BASE scope (ADR-162).
            parameters={"pid": project_id, "overlay_scope": scope},
            project_id=scope,
            write=False,
        ))
        findings: list[ReviewFinding] = []
        for row in query_rows(response):
            # `places` is a Cypher LIST and arrives as one. A malformed value is a
            # finding WITHOUT places rather than a crashed read: one unreadable row
            # must not cost the caller every other judgement.
            places_raw = _decode_places(row.get("places"))
            places = tuple(
                Place(file_path=str(p.get("path", "")), line=_line(p.get("line")))
                for p in places_raw
                if str(p.get("path", "")).strip()
            )
            findings.append(ReviewFinding(
                rule=str(row.get("rule") or ""),
                judgement=str(row.get("judgement") or ""),
                # An unreadable or absent severity is UNKNOWN, never the lowest
                # grade: a finding nobody graded and one graded `info` are
                # different facts, and this scale is what `reply.py` sorts by.
                severity=_severity(row.get("severity")),
                category=str(row.get("category") or ""),
                suggestion=str(row.get("suggestion") or ""), reasoning=str(row.get("reasoning") or ""),
                violates_fqn=str(row.get("violates_fqn") or ""), violates_name=_name_of(row),
                places=places,
                # WHY it has no place, when it has none: the page and the merge
                # request print the cause's own sentence. Kept only as "some cause
                # was recorded" until ADR-171, so every stored finding crossed the
                # wire as UNSPECIFIED and was explained by a cause it did not have.
                unplaceable=_unplaceable(row.get("unplaceable")),
                fingerprint=str(row.get("fingerprint") or ""),
                second_pass=str(row.get("second_pass") or ""),
                title=str(row.get("title") or ""),
                # Decoded by the codec that wrote it; an unreadable value is no
                # code rather than wrong code, and the codec logs it.
                excerpt=decode_excerpt(row.get("excerpt")),
                dismissal=_finding_mark(row),
            ))
        return tuple(findings)


def _finding_mark(row: dict[str, Any]) -> Dismissal | None:
    """The mark on a raised finding, or ``None`` when nobody marked it (ADR-162).

    Who and when only: the finding beside it is its own description, so the snapshot
    a mark keeps for the day its finding is no longer raised is not read here.
    Decided by the query's own ``dismissed`` flag rather than by a non-empty author —
    a mark written without a name is still a mark.
    """
    if str(row.get("dismissed", "")).lower() not in ("true", "1"):
        return None
    return Dismissal(
        fingerprint=str(row.get("fingerprint") or ""),
        dismissed_by=str(row.get("dismissed_by") or ""),
        dismissed_by_name=str(row.get("dismissed_by_name") or ""),
        dismissed_at=_wire_text(row.get("dismissed_at")),
    )


def _severity(raw: object) -> Severity | None:
    """The grade the model gave, or absence.

    A value the shared scale does not know is answered as absence rather than
    coerced: guessing would put a finding on the scale at a rank nobody assigned,
    and the surfaces sort by that rank.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return Severity(text)
    except ValueError:
        return None


def _unplaceable(raw: object) -> Unplaceable | None:
    """Why a stored finding has no place, or ``None`` when it has one or none was recorded.

    The node carries the cause's NAME (`authored.author_finding`). A name this reader does
    not know — a newer writer's cause — is answered as unknown rather than mapped to the
    nearest known one: the person reading it would be told a cause the reviewer did not
    have. Logged, because it means reader and writer run different releases.
    """
    name = str(raw or "").strip()
    if not name:
        return None
    try:
        return Unplaceable[name]
    except KeyError:
        logger.warning("a stored finding names a cause this reader does not know: %s", name)
        return None


def _line(raw: object) -> int | None:
    """A finding's line, or absence.

    Absence is the ordinary case: an architectural finding is about a package,
    and 650 such findings already exist in this graph. A zero here would be a
    line number nobody recorded, and the forge would place a comment on it.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _decode_places(raw: object) -> list[dict[str, Any]]:
    """The places list, as the query collected it.

    Returns an empty list for anything that is not one. That is not swallowing: a
    finding with no places is a legitimate state this domain already models (its
    `unplaceable` cause, or `NO_PLACE_RECORDED` without one), so an unreadable list
    degrades to the shape the reader can express instead of failing the whole read.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        logger.warning("a finding's places are not a list: %r", raw)
        return []
    return [item for item in raw if isinstance(item, dict)]
