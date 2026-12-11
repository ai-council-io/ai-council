"""The ledger, composed into nodes that outlive the process that made them.

This is the half of the plan's first property that the domain could not show::

    1  a run need not finish — it is resumable and monotonic: a checked unit
       is a SAVED RESULT, not a line in the log of a process that will die
       with the run

`test_an_interrupted_run_keeps_what_it_did` proves the second pass reuses what the
first did — within one `Ledger`, in one process. Nothing there survives a restart,
so "unbounded" rested on an object in memory. This module is what makes the claim
true across runs, and it is why it is a prerequisite for the age sweep, for the
MCP read side, and for step 5's display.

## What is written, and why it is two kinds of node

    review/state/<incarnation>          the LINE's coverage. One per line.
    review/unit/<incarnation>-<hash>    one per unit that produced a result.

The state node exists **even when the run selected nothing**, and that is the
whole reason the read side has three answers rather than two. A line nobody
reviewed has no node, so `never_reviewed` is the ABSENCE — while a run over an
empty diff writes `selected = 0` and says so. From the counts alone the two are
byte-identical; from presence they cannot be confused.

## Only a REVIEWED unit stores a result, and this is the load-bearing rule

`FAILED` and `WAIVED` mean the unit was not reviewed (`Outcome`'s own docstring
says so, and `_NEEDS_REASON` is the same split read from the other side). Storing
a fingerprint for one of them would make the next run's `decide_reuse` answer
`True` — so a unit that failed, or that a truncated run never reached, would come
back as REUSED and therefore as COVERED.

That is truncation healing itself into completeness, silently, one run later. The
plan forbids exactly this at the run level (*a truncation must not be taken for completeness*);
here it is the same rule one layer down, where nothing observable would report it.
So the reviewed set is DERIVED from `_NEEDS_REASON`'s complement rather than
listed again — a new outcome then has to answer the question instead of
defaulting into whichever list its author remembered.

## The incarnation is in the ADDRESS, not in a property to compare

A branch that comes back from `deleted` is a new incarnation of the name (D7), and
`branch_overlay_id` does not carry it — the overlay id of a recycled name is the
id of the dead line. A property plus a comparison would work and can be forgotten
at one read, and the direction of that mistake is "already checked": a fresh line
would silently inherit a dead line's verdicts.

Putting it in the address removes the comparison. Yesterday's nodes are not
addressable under today's incarnation, so the read finds nothing and answers
`never_reviewed` — which is the correct answer, reached with nothing to remember.
Same move as `OverlayKey` (D3) and as `author_finding`'s composed scope: shift
reachability rather than add a check.

## Addressed by PATH, not by the whole key

`ReviewUnit.lookup_paths()` says a stored result may be filed under the unit's
current path or, for a rename, under its previous one — paths, not keys. So the
address hashes the normalised path and the operation travels as a property.

The pairing that looks wrong is right: the same path under a different operation
finds the stored fingerprint and REFUSES it, because the operation is inside the
fingerprint. The reader gets "computed from different inputs" instead of a miss,
which is the more accurate of the two.

## What this module does NOT do

It composes nodes. There is no gRPC call here, no run, and no schedule — the write
belongs to the caller, and so does reading `BatchUpsertResponse` to find out how
many of these nodes actually landed. That count is not decoration: an edge or node
that fails to write leaves a line looking reviewed when its ledger never arrived.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from ai_council_shared.overlays import authored_overlay_props, branch_overlay_id

from review_service.domain.reconcile import (
    REVIEWED_OUTCOMES,
    Coverage,
    Ledger,
    Outcome,
    RuleReach,
)
from review_service.domain.unit_identity import Fingerprint, UnitKey, normalise_path

logger = logging.getLogger(__name__)

#: Neo4j labels. Declared here because review-service writes them and
#: graph-service indexes and reads them — the second spelling would not fail, it
#: would quietly stop matching, which is the failure `overlays.py` exists to
#: prevent for the overlay id itself.
STATE_LABEL = "ReviewState"
UNIT_LABEL = "ReviewUnitResult"
#: SHARED with the analyzer and the scanner on purpose: the unified problem feed
#: distinguishes a review finding by METADATA (`source_kind: 'model'`) rather than
#: by a label of its own, and the readers that wait for it are written that way —
#: `line_findings.line_findings_match` asks for `f:Finding AND f.source_kind = 'model'`.
#: A private label here would make every one of those reads miss silently.
FINDING_LABEL = "Finding"

_STATE_KIND = "review/state"
_UNIT_KIND = "review/unit"


@dataclass(frozen=True)
class OverlayNode:
    """A node as `BatchUpsert` wants it: address, label, string properties."""

    fqn: str
    label: str
    properties: dict[str, str]
    #: Properties this node writes only when they hold, named when they do not.
    #:
    #: The store MERGES (`SET n += properties`), so a key left out keeps whatever an
    #: earlier run wrote there: a clean run over a line kept the failure reasons of
    #: the run before it, and the page printed "100% covered" above "Not checked: 1"
    #: (measured 2026-09-23). The writer sends these as `absent_properties`, and
    #: graph-service removes each one.
    absent: tuple[str, ...] = ()


@dataclass(frozen=True)
class StoredResult:
    """What came back for one path, as the reconciliation needs to read it."""

    fingerprint: str
    operation: str
    outcome: str
    #: Who answered the stored verdict, as the host worker's endpoint named it (ADR-166);
    #: ``""`` when nobody did. Carried onto the unit when the verdict is REUSED, so a
    #: verdict written by one model is not presented as another's on the next run.
    answered_as: str = ""
    #: Whether a finding this verdict raised still waits for the second pass to confirm it
    #: (ADR-170). Such a verdict is not final, so `decide_reuse` sends the unit back to the
    #: reviewer rather than reusing it — otherwise a pass that failed once (a model's quota, a
    #: transport) left its finding unconfirmed until the file changed. Read from the findings'
    #: own stamps (`mark_awaiting_second_pass`), never stored twice on the unit.
    awaits_second_pass: bool = False


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def unit_address(*, project_id: str, repo_id: str, branch: str,
                 incarnation: str, path: str) -> str:
    """Where a unit's stored result lives.

    One segment after ``review/unit/``, following `author_finding`: FQNs are
    split on ``/`` to strip the repository segment, so a key carrying a
    separator changes the shape of the address for everyone who parses it — and
    a review unit's natural key IS a path, which is all separators.
    """
    scope = branch_overlay_id(project_id, repo_id, branch)
    return f"{scope}::{_UNIT_KIND}/{incarnation}-{_digest(normalise_path(path))}"


def state_address(*, project_id: str, repo_id: str, branch: str,
                  incarnation: str) -> str:
    """Where the line's coverage lives. One per line per incarnation."""
    scope = branch_overlay_id(project_id, repo_id, branch)
    return f"{scope}::{_STATE_KIND}/{incarnation}"


def compose_run(
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    incarnation: str,
    ledger: Ledger,
    fingerprints: Mapping[UnitKey, Fingerprint],
    reach: RuleReach | None,
    truncated: str = "",
    unmeasurable: str = "",
    reviewed_sha: str = "",
    reviewer_model: str = "",
    reviewed_from_sha: str = "",
    merged_in_sha: str = "",
    rechecked_because: Mapping[str, int] | None = None,
) -> tuple[OverlayNode, ...]:
    """The nodes that make this run's ledger survive the process.

    **The outcomes come from the LEDGER; the caller supplies only fingerprints.**
    A caller passing outcomes of its own would be a second record of what the run
    did, and two records of one set of units diverge with no symptom — until a
    unit that failed is stored as reviewed and comes back reused. The ledger
    already refuses an outcome for an unselected unit and a second outcome for
    one unit, so reading it keeps both guarantees instead of restating them.

    ``truncated`` is forwarded to :meth:`Ledger.finalise` so a run that stopped
    early stores WHY on every unit it never reached. ``unmeasurable`` is forwarded
    for the opposite kind of reason — the run finished, and its coverage is not a
    number — so the STATE node carries the same verdict the response does. A line
    whose stored state said `covered` while the response said `unmeasurable` would
    hand the next reader the claim this run refused to make.

    A unit that was not reviewed, or whose fingerprint is unusable, contributes
    no node. Both are silence rather than loss: the next run finds nothing stored
    and checks the unit, which is what it would have to do anyway.

    ``reviewed_sha`` and ``reviewer_model`` say WHAT was judged and BY WHOM
    (`Coverage.reviewed_sha`), and ``reviewed_from_sha`` / ``merged_in_sha`` where the judged
    change starts and which commit merged it (ADR-169). Defaulted to empty — "not recorded" —
    because leaving them out fails toward a reader that cannot tell which commit was reviewed,
    never toward one told the wrong commit.

    ``rechecked_because`` is why the units this run did not reuse were judged instead
    (`Coverage.rechecked_because`, ADR-170): the planner's word, stored so the page can say it.
    """
    coverage = replace(
        ledger.finalise(reach=reach, truncated=truncated, unmeasurable=unmeasurable),
        reviewed_sha=reviewed_sha,
        reviewer_model=reviewer_model,
        reviewed_from_sha=reviewed_from_sha,
        merged_in_sha=merged_in_sha,
        rechecked_because=dict(rechecked_because or {}),
    )
    nodes = [_state_node(
        project_id=project_id, repo_id=repo_id, branch=branch,
        incarnation=incarnation, coverage=coverage, truncated=truncated,
    )]
    nodes.extend(
        _unit_node(
            project_id=project_id, repo_id=repo_id, branch=branch,
            incarnation=incarnation, key=key, outcome=outcome, reason=reason,
            fingerprint=fingerprints[key], answered_as=ledger.answered_as_of(key),
        )
        for key, outcome, reason in ledger.results()
        if _is_storable(outcome, fingerprints.get(key))
    )
    return tuple(nodes)


def _is_storable(outcome: Outcome, fingerprint: Fingerprint | None) -> bool:
    """Whether this unit's result may be offered to a later run.

    Both halves are necessary and neither is sufficient. An unreviewed unit has
    no result to offer; a reviewed unit whose fingerprint could not be computed
    has one and no way to say what it was computed FROM, so offering it would be
    offering a verdict with no conditions attached — which is what `decide_reuse`
    exists to refuse.
    """
    return (
        outcome in REVIEWED_OUTCOMES
        and fingerprint is not None
        and not fingerprint.unusable_reason
        and bool(fingerprint.value)
    )



#: Where the failure index lives on a `:ReviewState` node.
#:
#: `Coverage.reasons` is a map and a Neo4j node property is not, so the index is
#: ENCODED. Encoder and decoder live in this one module deliberately: two halves
#: of a format in two files drift, and the drift is silent — a reader that parses
#: nothing answers `{}`, which is exactly the "no reasons" this exists to stop.
_REASONS_PROPERTY = "failure_reasons"

#: What the decoder says when the property is there and unreadable. Named rather
#: than empty, because `{}` would tell the reader every unit was accounted for
#: about a node whose index we failed to parse — the same rule `_rule_reach`
#: follows one file over: unparseable is UNKNOWN, never zero.
_REASONS_UNREADABLE = "the stored reason index could not be read"


def _counts(raw: object) -> dict[str, int] | None:
    """A count map as a state node stores it: ``{}`` when the property is absent or empty,
    ``None`` when it is there and cannot be read.

    ONE parse for the three maps a `:ReviewState` node carries — `failure_reasons`,
    `answered_by`, `rechecked_because`. Three copies of it would drift, and a copy that parses
    nothing answers ``{}``, the one answer each map exists to avoid when it is not true. What an
    unreadable map MEANS differs per map, so each decoder below decides that for itself.
    """
    if raw is None or not str(raw).strip():
        return {}
    try:
        decoded = json.loads(str(raw))
        if not isinstance(decoded, dict):
            raise TypeError(decoded)  # noqa: TRY301 — one refusal path below
        return {str(key): int(count) for key, count in decoded.items()}
    except (ValueError, TypeError):
        return None


def _node_count(row: Mapping[str, Any], name: str) -> int:
    """A counter of the node, for a fallback's own count. A production reader never arrives
    with an unreadable one — `_count` refuses a state node missing a counter before coverage is
    assembled — so the `0` is a floor for a direct caller, not a number invented in practice."""
    try:
        return int(str(row.get(name, "0")).strip() or "0")
    except ValueError:
        return 0


def coverage_reasons(row: Mapping[str, Any]) -> dict[str, int]:
    """The failure index a stored run recorded, decoded from its node.

    Returns `{}` for a node that recorded none — which is a FACT, not an absence
    to paper over: a run where nothing failed leaves nothing unexplained, and the
    writer stores no property for it.

    What it does NOT do: it cannot tell a node written before this field existed
    from one whose run had no failures. Both read `{}`. That ambiguity is real and
    bounded — `failed` sits beside it, so a reader seeing `failed > 0` with no
    reasons knows it is looking at an old node rather than a clean run, and that
    pair is what the UI should branch on if it ever needs to.
    """
    decoded = _counts(row.get(_REASONS_PROPERTY))
    if decoded is not None:
        return decoded
    # The count is the node's OWN `failed`: that is exactly the population left
    # unexplained by the unreadable index.
    return {_REASONS_UNREADABLE: _node_count(row, "failed")}


#: Where the count of who answered lives on a `:ReviewState` node (ADR-166) — encoded
#: like the failure index, and for the same reason: a node property cannot hold a map.
_ANSWERED_BY_PROPERTY = "answered_by"


def coverage_answered_by(row: Mapping[str, Any]) -> dict[str, int]:
    """Who answered a stored run's units, decoded from its node (`Coverage.answered_by`).

    ``{}`` for a node that recorded none — nobody named a model, which the writer stores
    as NO property. An index that cannot be read is also ``{}``, and deliberately so: the
    alternative is naming a model nobody reported, and "unknown" is what ``{}`` already
    means here. The unreadable case is logged, because it is a writer defect.
    """
    raw = row.get(_ANSWERED_BY_PROPERTY)
    decoded = _counts(raw)
    if decoded is None:
        logger.warning(
            "stored review state carries an unreadable %s: %r", _ANSWERED_BY_PROPERTY, raw,
        )
        return {}
    return decoded


#: Where the reasons a stored run judged units instead of reusing them live on a
#: `:ReviewState` node (`Coverage.rechecked_because`, ADR-170) — encoded like the failure index.
_RECHECKED_PROPERTY = "rechecked_because"

#: What the decoder says when that index is there and unreadable: UNKNOWN over the units the
#: node itself says were not reused. Never ``{}``, which would claim every unit was reused.
_RECHECKED_UNREADABLE = "the stored recheck index could not be read"


def coverage_rechecked_because(row: Mapping[str, Any]) -> dict[str, int]:
    """Why a stored run judged units rather than reusing them, decoded from its node.

    ``{}`` for a node that recorded none, which is one of two states: every unit was reused,
    or the node predates the field. The counts beside it tell them apart — ``reused ==
    selected`` is the first — and a reader must not collapse them: "why the others were
    judged was not recorded" is not "there were no others".
    """
    decoded = _counts(row.get(_RECHECKED_PROPERTY))
    if decoded is not None:
        return decoded
    unreused = _node_count(row, "selected") - _node_count(row, "reused")
    return {_RECHECKED_UNREADABLE: max(unreused, 0)}


#: What `_state_node` writes only when it holds. The set is pinned from the
#: composer's behaviour, not from this tuple, in
#: `tests/unit/test_review_service/test_a_rewritten_state_keeps_nothing_from_the_run_before.py`:
#: a property made conditional and left out of here fails there.
_STATE_WRITTEN_WHEN_HELD = (
    "rules_with",
    "rules_without",
    "rules_unknown",
    "rules_entity_unreachable",
    _REASONS_PROPERTY,
    "unmeasurable_reason",
    "truncated",
    "reviewed_sha",
    "reviewer_model",
    "reviewed_from_sha",
    "merged_in_sha",
    _ANSWERED_BY_PROPERTY,
    _RECHECKED_PROPERTY,
)


def _state_node(
    *, project_id: str, repo_id: str, branch: str, incarnation: str,
    coverage: Coverage, truncated: str,
) -> OverlayNode:
    properties = {
        # Join keys for the age sweep, carried as PROPERTIES rather than parsed
        # back out of the address. An overlay fqn's `split('::')[1]` is the
        # overlay KEY, not a path — measured on this graph — so anything that
        # reverse-parses one eventually reads one for the other. The address
        # stays the identity; these say what it is about.
        "repo_id": repo_id,
        "branch": branch,
        "selected": str(coverage.selected),
        "reused": str(coverage.reused),
        "checked": str(coverage.checked),
        "failed": str(coverage.failed),
        "waived": str(coverage.waived),
        "verdict": coverage.verdict,
        "incarnation": incarnation,
        **authored_overlay_props(),
    }
    if coverage.rule_reach is not None:
        # Written only when MEASURED. A node property that is absent and one set
        # to "0" are the two states this field exists to keep apart: absent means
        # the run did not record what it had to judge against, "0" means it
        # recorded that nothing did. Writing zeros unconditionally would turn
        # every pre-existing stored run into a claim that the project has no
        # review rules — inventing a measurement for runs that never took one.
        properties["rules_with"] = str(coverage.rule_reach.with_rules)
        properties["rules_without"] = str(coverage.rule_reach.without_rules)
        properties["rules_unknown"] = str(coverage.rule_reach.unknown)
        # Inside the same guard, and for the same reason: a run that recorded no
        # reach recorded nothing about entity reachability either, and a "0"
        # written for it would claim every file of that run was on the base.
        properties["rules_entity_unreachable"] = str(
            coverage.rule_reach.entity_rules_could_not_bind,
        )
    if coverage.reasons:
        # Written only when there IS an index, so its absence stays a fact rather
        # than a shape. The map is encoded because a node property cannot hold
        # one — see `_REASONS_PROPERTY`.
        #
        # Why it is stored at all, which is the part that was missing: `failed`
        # crosses to every reader and the causes did not, so a stored run said
        # "five units were not reviewed" and could not say why. Measured live
        # 2026-09-11 on `release-2026-09-07-1430`: `failed: 5`, `reasons: {}`.
        # `Coverage.reasons` carries its own instruction about that — a failed
        # bucket with no reasons sends the reader to the logs, which is the one
        # place a report exists to save them from.
        properties[_REASONS_PROPERTY] = json.dumps(
            coverage.reasons, sort_keys=True, ensure_ascii=False,
        )
    if coverage.unmeasurable_reason:
        # Stored WITH the verdict it explains, and only when there is one.
        #
        # `verdict` already crosses to the read path, so a stored `unmeasurable`
        # whose reason stayed behind would come back as a refusal to state
        # coverage with nothing saying why — indistinguishable from the OTHER
        # absence (`rate` is None over an empty selection), which means the
        # opposite. Unreachable today, because the only producer of a reason has
        # no line to store on; written anyway, because "the verdict is stored and
        # the reason is not" is a trap a later road would fall into silently.
        properties["unmeasurable_reason"] = coverage.unmeasurable_reason
    if truncated.strip():
        # Stored separately from the swept units' reason so a reader can tell a
        # run that STOPPED from one whose units happened to fail: the first is a
        # statement about the run, the second about the code.
        properties["truncated"] = truncated
    if coverage.reviewed_sha.strip():
        # WHICH commit this state is a review OF (ADR-160). Without it a reader
        # can only guess from the line's current watermark, which moves when the
        # branch is analysed again and says nothing about when it was reviewed.
        properties["reviewed_sha"] = coverage.reviewed_sha
    if coverage.reviewer_model.strip():
        properties["reviewer_model"] = coverage.reviewer_model
    if coverage.reviewed_from_sha.strip():
        # Where the reviewed change starts (ADR-169) — with `reviewed_sha`, the range a
        # person reads as "Reviewed <from>..<head>".
        properties["reviewed_from_sha"] = coverage.reviewed_from_sha
    if coverage.merged_in_sha.strip():
        properties["merged_in_sha"] = coverage.merged_in_sha
    if coverage.answered_by:
        # Who ANSWERED, beside who it is signed by (ADR-166). Only when somebody was
        # named, so its absence stays "nobody named a model" rather than a shape.
        properties[_ANSWERED_BY_PROPERTY] = json.dumps(
            dict(coverage.answered_by), sort_keys=True, ensure_ascii=False,
        )
    if coverage.rechecked_because:
        # Why the units not reused were judged instead (ADR-170) — the page's only source for
        # it. Only when there is one: a later run that reuses everything names the property in
        # `absent`, so a retry's "never confirmed" does not outlive the run it describes.
        properties[_RECHECKED_PROPERTY] = json.dumps(
            dict(coverage.rechecked_because), sort_keys=True, ensure_ascii=False,
        )
    return OverlayNode(
        fqn=state_address(
            project_id=project_id, repo_id=repo_id,
            branch=branch, incarnation=incarnation,
        ),
        label=STATE_LABEL,
        properties=properties,
        absent=tuple(key for key in _STATE_WRITTEN_WHEN_HELD if key not in properties),
    )


def _unit_node(
    *, project_id: str, repo_id: str, branch: str, incarnation: str,
    key: UnitKey, outcome: Outcome, reason: str, fingerprint: Fingerprint,
    answered_as: str = "",
) -> OverlayNode:
    properties = {
        # Same join keys as the state node, same reason — see `_state_node`.
        "repo_id": repo_id,
        "branch": branch,
        "operation": key.operation,
        "path": normalise_path(key.path),
        "fingerprint": fingerprint.value,
        "outcome": str(outcome),
        "incarnation": incarnation,
        **authored_overlay_props(),
    }
    if reason.strip():
        properties["reason"] = reason
    if answered_as.strip():
        # Who answered this verdict (ADR-166) — rewritten as-is when the next run
        # REUSES it, so it outlives the run that obtained it.
        properties["answered_as"] = answered_as
    return OverlayNode(
        fqn=unit_address(
            project_id=project_id, repo_id=repo_id, branch=branch,
            incarnation=incarnation, path=key.path,
        ),
        label=UNIT_LABEL,
        properties=properties,
        # The unit's address is stable across runs, so a re-review without a
        # reason — or answered by a model nobody named — must not keep what an
        # earlier run stored for it.
        absent=tuple(k for k in ("reason", "answered_as") if k not in properties),
    )


def restore_results(rows: Sequence[Mapping[str, str]]) -> dict[str, StoredResult]:
    """Stored unit results, keyed by the PATH a later run will look them up by.

    Keyed by path rather than by :class:`UnitKey` because that is what
    :meth:`ReviewUnit.lookup_paths` offers: a renamed file must be able to find
    what was said about it under its old name, and its key has already changed.

    A row missing either half is dropped rather than half-read. A stored result
    with no fingerprint would be reused unconditionally by `decide_reuse`'s
    ``stored != current.value`` test only if it compared equal — it does not, but
    an empty string there is indistinguishable from "nothing stored", so keeping
    it would put a value in the map that means the same as its absence.
    """
    restored: dict[str, StoredResult] = {}
    for row in rows:
        path = normalise_path(row.get("path", ""))
        fingerprint = row.get("fingerprint", "")
        if not path or not fingerprint:
            continue
        restored[path] = StoredResult(
            fingerprint=fingerprint,
            operation=row.get("operation", ""),
            outcome=row.get("outcome", ""),
            answered_as=row.get("answered_as", ""),
        )
    return restored


def mark_awaiting_second_pass(
    results: Mapping[str, StoredResult], review_units: Iterable[str],
) -> dict[str, StoredResult]:
    """The stored results, with every unit an unconfirmed finding speaks for marked (ADR-170).

    ``review_units`` is what each unconfirmed finding carries as its `review_units` property —
    the units it speaks for, one per line (`domain/authored.py`). A finding placed nowhere speaks
    for every unit of its call, so it marks them all: one verdict of the call would not retire it
    on its own, and one judged again would not confirm it.

    A path with no stored result has nothing to mark — it is judged anyway. Keys are compared
    normalised, the way `restore_results` files them.
    """
    waiting = {
        normalise_path(path)
        for units in review_units
        for path in units.split("\n")
        if path.strip()
    }
    return {
        path: replace(result, awaits_second_pass=True) if path in waiting else result
        for path, result in results.items()
    }


def stored_result(
    stored: Mapping[str, StoredResult], lookup_paths: Sequence[str],
) -> StoredResult | None:
    """The stored result a unit's reconciliation reads, or ``None`` for a miss.

    Takes the paths in the order :meth:`ReviewUnit.lookup_paths` gives them —
    current name first, previous name second — so a rename finds its predecessor
    only when nothing is filed under the new name. The ONE lookup rule: the plan
    compares its fingerprint and carries who answered it from the same result.
    """
    for path in lookup_paths:
        found = stored.get(normalise_path(path))
        if found is not None:
            return found
    return None
