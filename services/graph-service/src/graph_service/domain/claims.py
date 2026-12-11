"""A knowledge entry's position on one line of work — what knowledge review stands behind (ADR-195).

## What it does not do

- It decides nothing. A claim is written by `apply_claim_delta`, from a reviewer's verdict, and by
  `write_baseline_positions`, which records the code an entry was written on and no verdict at all
  (`claim_baselines`, KC-2.20); nothing here calls a model or judges whether a claim holds.
- It does not judge whether the reader may see an ENTRY. `claims_for_reader` answers for the
  entries its caller passes, and a caller passes what it has already read through the delivery
  predicates (draft ownership, deletion, archive, provisional expiry). It narrows by line only.
- It does not see a file a branch deleted. An overlay holds the files its branch changed, and a
  deleted file leaves no node behind, so `fingerprints_on_line` answers for it from the layer
  below: the symbols of a deleted file read as present. A symbol removed from a file the branch
  changed reads as absent.
- It resolves the names of functions and classes only (`resolve_names_on_line`). A path in a
  claim's text names a file, and a file is measured only through what the entry is bound to
  (`fine_bound`, `stand_in_code`); a constant, a key or a table is no graph entity at all. Such
  names stay unresolved, and an unresolved name moves nothing. A
  dotted name (`runner.create_plugin_manager`) is matched against the FQN's tail, which is how
  Python spells it; another language's member separator is not read.
- It caches nothing: each read walks the reader's lines once (`visibility.reader_lines`).
- A delta adds relations and never removes one. A relation is withdrawn by undoing the delta
  that made it — from the position or into it — or by archiving the claim it leaves from.
- It decides no verdict's meaning: what a verdict becomes is `claim_application`'s (KC-2.7).
- An entry delivery shows to nobody — deleted, archived, provisional, or a draft — gets no claim:
  review covers what delivery shows (`drafts.delivery_visibility_filter`, read with no reader), and
  the journal (`:ClaimDelta`) is read without those predicates.

## The model

A claim is the position of ONE entry on ONE line — what review found about the entry there: the
code it was checked on and the MARKS review set (KC-2.19, R-KR-48) — "outdated since C" with what
the code does now, "the code diverges from this decision since C", "superseded by" (in whole or in
part, in the reviewer's words, KR-41), "disputes". It
never restates the entry: the entry is delivered as its author wrote it, with its marks beside it.
At most one ``:KnowledgeClaim`` per entry and line incarnation, under a derived FQN. A review on a
line therefore rewrites that line's position in place and never touches another line's — the
status of one branch cannot leak onto another, because there is nothing shared to leak through.

A position written for a pair task alone carries no code check (``kind`` ""): it is where a
relation leaves from or arrives at, nothing more.

A reader draws from the lines reachable from its own (`visibility.reader_lines`, the reachability
of every knowledge read) and takes, per entry, the position of the NEAREST line. Positions at the
same distance — a branch merged into the reader's line sits at that line's distance — go to the
latest verdict. A position on a line the reader cannot reach does not exist for that reader.

Relations between claims — one replaces another (``SUPERSEDES``), two contradict
(``DISPUTES``) — stand on a line only where both ends are their entries' positions and the
claim the relation leaves from is not archived. So a replacement decided on a feature branch
marks the replaced entry on that branch and nowhere else until the branch is merged; and a
replacing claim found false stops replacing anything. A superseded entry is not hidden: it is
delivered whole, with "superseded by" and the reviewer's words beside it.

What a reader is told is derived at read time and never stored (`label_for`): "verified on code
C" when every fingerprint the claim was checked against equals the reader's own, "verified on
other code" when any differs or is gone, "the code diverges at C" for a decision — never rewritten
to match the code (R-KR-14) — or for a description checked on code OLDER than the entry, which may
describe work not committed yet, "outdated at C" with the reviewer's words for what the code does
for a description the code at least as new as the entry contradicts (R-KR-13), a measurement's
date, "superseded", "not checked on code" for a position a pair task wrote, or "not yet verified"
when no reachable line holds a position. Every label says whether the entry's text changed since
review read it (``of_earlier_text``): a mark is about the text it was set on. An archived claim —
false since it was written — is not delivered at all; the archive is reversible.

A relation is written by the operation on the reviewed entry's position, in either direction:
``supersedes`` leaves its position, ``superseded_by`` enters it from the replacing one. Either way
the edge carries the delta that made it, and undoing that delta takes it.

Every applied change writes one ``:ClaimDelta`` with the claim before and after, the verdict and
its evidence, and the entry hash the reviewer read. Each operation is compare-and-set twice: on
the entry's ``content_hash`` (an entry edited since the reviewer read it is reviewed again,
R-KR-23) and on the claim's ``state_hash`` (a position changed since it was read is not
overwritten). `undo_claim_delta` applies the inverse and leaves the original row marked.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, get_args

from ai_council_shared.graph_labels import base_entity_mark, node_type_expr
from ai_council_shared.knowledge_review import code_predates_claim
from ai_council_shared.subject_terms import subject_terms_ranked

from graph_service.domain import visibility
from graph_service.domain.branches import branch_fqn
from graph_service.domain.claim_line_text import LineView, ReviewLine, line_view, with_entries
from graph_service.domain.file_scope import FILES_UNDER_CYPHER, anchors_for_paths

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

CLAIM_LABEL = "KnowledgeClaim"
DELTA_LABEL = "ClaimDelta"

#: The longest words a mark carries — what the code does now, what two entries dispute. What a
#: reader is told beside an entry, not a retelling of it (`knowledge_review.MARK_WORDS_LIMIT`).
MARK_WORDS_LIMIT = 400

ClaimKind = Literal["code_description", "decision", "measurement"]
CLAIM_KINDS: frozenset[str] = frozenset(get_args(ClaimKind))
#: The kinds code says nothing about (invariant 3 of the knowledge-review programme, R-KR-58): a
#: decision is a choice the code may depart from without the decision becoming false (R-KR-14), and
#: a measurement is a fact of its date (R-KR-15). Neither has a verdict the code can overturn —
#: `claim_application.plan_code_verdict` marks a decision only `code_diverges` and a measurement not
#: at all — so a review of either against code is a call to the model with no possible outcome.
#: Measured on stable 2026-10-20: 556 of 1 034 answered code tasks over five days stood on one.
KINDS_NOT_CHECKED_BY_CODE: frozenset[str] = frozenset({"decision", "measurement"})
OpKind = Literal["add", "change", "retire"]
OP_KINDS: frozenset[str] = frozenset(get_args(OpKind))
Standing = Literal["current", "superseded", "archived", "unchecked"]
LabelKind = Literal[
    "verified_on_code", "verified_on_other_code", "check_pending", "code_diverges", "outdated", "measured",
    "superseded", "archived", "not_checked_on_code", "not_yet_verified",
]

#: A fingerprint nobody knows — the line left the commit checked before the verdict's code was read
#: (`claim_application._code_off_commit`). Never equal to a fingerprint, and never «the code moved»:
#: the reader is told the check is not compared yet (`check_pending`), and the sweep completes it from
#: the files git says did not change in between (`claim_measure`, KR-14).
UNKNOWN_FINGERPRINT = ""

# Why an operation was refused. A caller re-reviews on the first three and reports the rest.
REFUSED_ENTRY_CHANGED = "entry_changed"
REFUSED_CLAIM_CHANGED = "claim_changed"
REFUSED_TARGET_NOT_POSITION = "target_not_a_position_on_this_line"
REFUSED_ENTRY_MISSING = "entry_missing"
#: Deleted, archived, provisional or a draft: delivery shows it to nobody, and review covers what
#: delivery shows (`drafts.delivery_visibility_filter`, read with no reader).
REFUSED_ENTRY_NOT_REVIEWABLE = "entry_not_reviewable"
REFUSED_LINE_UNKNOWN = "line_unknown"
REFUSED_INVALID = "invalid"
REFUSED_DUPLICATE = "entry_twice_in_one_delta"

_DIGEST_DIGITS = 16


@dataclass(frozen=True)
class CodeCheck:
    """What a claim was checked against: the line's commit, and the code it names.

    ``fingerprints`` maps an entity's identity — its FQN without the layer prefix, the same in
    the base and in every overlay — to the ``ast_fingerprint`` it had on the line. Only measured
    symbols are here; a claim naming none cannot be compared with a reader's code.
    """

    commit: str
    fingerprints: Mapping[str, str] = field(default_factory=dict)
    unresolved_names: tuple[str, ...] = ()


#: The longest text of what a position keeps of its verdict's grounds (`stored_grounds`, KR-10). A
#: verdict's grounds are a few quotes — over the 2 234 answered code tasks of ai_council on stable
#: (2026-10-22) p50 926, p99 2 893, max 6 470 characters — so the ceiling only keeps a node from
#: growing without bound.
GROUNDS_JSON_LIMIT = 16_000


@dataclass(frozen=True)
class Ground:
    """One verbatim ground of a code verdict: the source the reviewer read, where, and its words
    (R-KR-09, R-KR-16)."""

    source: str
    ref: str
    quote: str


@dataclass(frozen=True)
class ClaimContent:
    """What a review found about an entry on a line (R-KR-13…15, R-KR-48).

    ``kind`` "" is a position no verdict about the code was given for: the code its entry was
    written on (`claim_baselines`, KC-2.20), or a position a pair task wrote. It holds no divergence
    and no date — only, at most, that code and the relations its operation carries.
    """

    kind: ClaimKind | Literal[""]
    check: CodeCheck
    #: A measurement's date — it is delivered with it and never checked against code (R-KR-15).
    measured_at: str = ""
    #: The commit at which the code was found to diverge from the claim, and the reviewer's words for
    #: what the code does instead. A decision is kept and labelled (R-KR-14); a description is
    #: replaced by what the code does when that code is at least as new as the claim (R-KR-13).
    diverges_since: str = ""
    divergence: str = ""
    #: When the checked commit was made and when the entry version reviewed was written — the order
    #: that decides whether a divergence can show the claim false (`code_predates_claim`).
    code_committed_at: str = ""
    written_at: str = ""
    #: Whether a review read the entry WHOLE against the code (KC-2.35): a first check asked with no
    #: diff, or a change check over a position that was. None — not said: a position with no code
    #: verdict, or one written before the form was recorded. Only a whole check makes «verified on
    #: code» true; a diff task answers whether a change broke the entry (KC-2.34).
    checked_whole: bool | None = None
    #: What the verdict that set ``check`` READ (KR-10): the identities of ``check`` its reviewer
    #: named as checked (`named_identities`), and its verbatim grounds. Not the position's state —
    #: compare-and-set reads what review FOUND, and a position written before these existed keeps
    #: its hash — but written and journalled with it, so an undo takes them back with the check.
    #: Empty for a position no code verdict wrote; a pair verdict carries them over unchanged.
    #: ``grounds_cut``: the grounds did not fit `GROUNDS_JSON_LIMIT` and some were left out.
    checked_symbols: tuple[str, ...] = ()
    grounds: tuple[Ground, ...] = ()
    grounds_cut: bool = False


@dataclass(frozen=True)
class Provenance:
    """Who produced the verdict: the review run, the model, every pass (R-KR-17, R-KR-18)."""

    review_run: str
    model: str
    passes: tuple[Mapping[str, str], ...] = ()


@dataclass(frozen=True)
class Supersession:
    """This claim supersedes ``claim_fqn`` from ``since_commit`` on (R-KR-25), in the reviewer's words
    when it has them (KR-41) — what is superseded, which may be one point of the other entry, not all
    of it. Empty words are a supersession said without them, never a dispute's stand-in phrase."""

    claim_fqn: str
    since_commit: str
    wording: str = ""


@dataclass(frozen=True)
class Dispute:
    """This claim and ``claim_fqn`` contradict each other, in these words (R-KR-31)."""

    claim_fqn: str
    wording: str


@dataclass(frozen=True)
class ClaimOp:
    """One change to one entry's position on the delta's line (R-KR-21).

    ``add`` writes a position the line does not hold yet; ``change`` replaces the one it holds;
    ``retire`` archives it, with the reason it was false since it was written (R-KR-26).
    ``entry_hash_read`` and ``claim_hash_read`` are what the reviewer read — the entry's
    ``content_hash`` and the position's ``state_hash`` (empty for ``add``).
    """

    op: OpKind
    entry_fqn: str
    entry_hash_read: str
    claim_hash_read: str = ""
    content: ClaimContent | None = None
    reason: str = ""
    provenance: Provenance = field(default_factory=lambda: Provenance(review_run="", model=""))
    supersedes: tuple[Supersession, ...] = ()
    disputes: tuple[Dispute, ...] = ()
    #: Positions that replace this one: the edge leaves FROM them TO this claim (R-KR-25) — a
    #: verdict «superseded by X» on the entry under review.
    superseded_by: tuple[Supersession, ...] = ()
    #: The reviewer's verdict object and its verbatim evidence (R-KR-09, R-KR-16), journalled.
    verdict: Mapping[str, Any] = field(default_factory=dict)
    #: The tier of the review that answered it — `short` or `agent` (KR-8); empty when the
    #: worker that answered predates the field. Journalled, so a reader of an APPLIED verdict
    #: can still tell which call was spent on it.
    tier: str = ""
    evidence: tuple[Mapping[str, str], ...] = ()
    #: The review request whose verdict this is — "" for an operation no review produced.
    request_fqn: str = ""


@dataclass(frozen=True)
class AppliedOp:
    entry_fqn: str
    op: str
    claim_fqn: str
    delta_fqn: str


@dataclass(frozen=True)
class RefusedOp:
    entry_fqn: str
    op: str
    reason: str
    detail: str = ""


@dataclass
class DeltaOutcome:
    """What a delta did. ``mismatched`` lists claims whose read-back differs from what was
    written (R-KR-24) — an answer the caller must act on, never a log line."""

    line_fqn: str
    applied: list[AppliedOp] = field(default_factory=list)
    refused: list[RefusedOp] = field(default_factory=list)
    mismatched: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class StoredClaim:
    fqn: str
    entry_fqn: str
    line_fqn: str
    kind: str
    check: CodeCheck
    #: The entry's ``content_hash`` the review read — what "the entry changed since" is judged by.
    entry_hash: str
    #: The position marks its entry outdated (`is_outdated`), as stored when it was written.
    outdated: bool
    measured_at: str
    diverges_since: str
    divergence: str
    code_committed_at: str
    written_at: str
    archived_at: str
    archive_reason: str
    provenance: Provenance
    state_hash: str
    updated_at: str
    #: `ClaimContent.checked_whole` as stored; None when the node does not say.
    checked_whole: bool | None = None
    #: `ClaimContent.checked_symbols` / ``grounds`` / ``grounds_cut`` as stored (KR-10); empty and
    #: not cut on a position written before they were.
    checked_symbols: tuple[str, ...] = ()
    grounds: tuple[Ground, ...] = ()
    grounds_cut: bool = False


@dataclass(frozen=True)
class Relation:
    """A relation standing on the reader's line, seen from one of its claims."""

    claim: StoredClaim
    since_commit: str = ""
    wording: str = ""


@dataclass(frozen=True)
class ReaderClaim:
    """An entry's position as a reader on one line sees it."""

    entry_fqn: str
    standing: Standing
    claim: StoredClaim | None = None
    hops: int | None = None
    #: The visible positions that replace this one — deliver it only as their history line.
    superseded_by: tuple[Relation, ...] = ()
    #: The positions this one replaces — its history lines (R-KR-25).
    replaces: tuple[Relation, ...] = ()
    #: Positions it contradicts, either way round, with the wording (R-KR-31).
    disputes: tuple[Relation, ...] = ()


@dataclass(frozen=True)
class ClaimLabel:
    kind: LabelKind
    #: The commit the claim was checked on; for ``code_diverges`` and ``outdated`` the commit at
    #: which the code was found to diverge.
    commit: str = ""
    measured_at: str = ""
    #: For ``verified_on_code``, ``code_diverges`` and ``outdated``: False when the check named no
    #: fingerprinted code, so nothing on the reader's line could be compared; None for the rest.
    comparable: bool | None = None
    #: The identities whose code on the reader's line differs from the code checked, or is gone —
    #: for ``verified_on_other_code``, and for a mark (``outdated``, ``code_diverges``) set on code
    #: other than the reader's.
    differs: tuple[str, ...] = ()
    archive_reason: str = ""
    #: For ``code_diverges`` and ``outdated``: what the reviewer found the code doing instead.
    divergence: str = ""
    #: For ``code_diverges`` and ``outdated``: True when the code checked is older than the entry
    #: (it may describe work not committed yet), False when it is as new or newer — always False for
    #: ``outdated`` — and None when the order is unknown.
    code_predates_entry: bool | None = None
    #: The entry's text changed since review read it: what the label says is about an earlier
    #: version. None when the caller did not say what the text is now.
    of_earlier_text: bool | None = None
    #: KR-14. The identities of the check whose code was never compared: the verdict was recorded
    #: after its line left the commit checked, and their files changed in between (`UNKNOWN_FINGERPRINT`)
    #: — ``check_pending`` when nothing measured differs; beside any other label of a code check too.
    #: ``measured`` — how many of the check's identities do carry the code they were checked on.
    pending: tuple[str, ...] = ()
    measured: int = 0


@dataclass(frozen=True)
class NameResolution:
    resolved: Mapping[str, str]
    ambiguous: Mapping[str, tuple[str, ...]]
    unresolved: tuple[str, ...]


# ---------------------------------------------------------------------------
# Identity and hashing
# ---------------------------------------------------------------------------


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_DIGEST_DIGITS]


def claim_fqn_for(project_id: str, entry_fqn: str, line_fqn: str, incarnation: str) -> str:
    """The one address of an entry's position on a line incarnation.

    The incarnation is part of it: a branch name reused after a deletion is another line of work,
    and its positions must not be the dead line's (ADR-061 §12).
    """
    return f"{project_id}::claim/{_digest(entry_fqn)}/{_digest(f'{line_fqn}#{incarnation}')}"


def entity_identity(fqn: str, layer: str) -> str:
    """An entity's FQN without its layer prefix — the same in the base and in every overlay."""
    prefix = f"{layer}::"
    return fqn[len(prefix):] if fqn.startswith(prefix) else fqn


#: The persisted fields a claim's state is made of, in the order the hash reads them.
_STATE_FIELDS = (
    "entry_fqn", "entry_hash", "kind", "outdated", "measured_at", "diverges_since", "divergence",
    "code_committed_at", "written_at", "verified_commit", "verified_fingerprints",
    "unresolved_names", "review_run", "model", "passes", "archived_at", "archive_reason",
    "checked_whole",
)
#: Fields added to the state after positions were written: hashed only when set, so every state
#: written before them keeps its hash. Undo compares the hash of a delta's ``after`` with the node's
#: (`undo_application`); hashing an absent field as "" would refuse the undo of every earlier delta.
_STATE_FIELDS_HASHED_WHEN_SET = frozenset({"checked_whole"})
#: What the verdict behind a position's check read (`ClaimContent.checked_symbols`, KR-10): written
#: and journalled with the state, so an undo restores it with the check, and never hashed — compare-
#: and-set judges what review FOUND, and a position written before these keeps its hash.
_READING_FIELDS = ("checked_symbols", "grounds_json", "grounds_cut")


def state_hash(state: Mapping[str, Any]) -> str:
    """The hash compare-and-set reads a claim by (``state_hash`` on the node)."""
    canonical = json.dumps({
        key: str(state.get(key) or "") for key in _STATE_FIELDS
        if key not in _STATE_FIELDS_HASHED_WHEN_SET or state.get(key)
    }, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def checked_whole(claim: StoredClaim | None) -> bool:
    """Whether ``claim`` holds a code verdict a review gave reading the entry whole (KC-2.35).

    A position with no code verdict was checked by nobody; one whose form is not said was written
    before the form was recorded, and is taken as not whole — asking it whole once costs a review,
    taking it as whole would keep a «verified» nobody verified.
    """
    return claim is not None and bool(claim.kind) and claim.checked_whole is True


def is_outdated(content: ClaimContent) -> bool:
    """A description the code at least as new as the entry contradicts — the mark «outdated since C»
    (R-KR-13). A decision the code departs from is not outdated (R-KR-14), and a divergence found on
    code older than the entry may be work not committed then: neither is."""
    return (
        content.kind == "code_description" and bool(content.diverges_since)
        and code_predates_claim(content.code_committed_at, content.written_at) is False
    )


def _content_state(
    entry_fqn: str, entry_hash: str, content: ClaimContent, provenance: Provenance,
) -> dict[str, str]:
    return {
        "entry_fqn": entry_fqn,
        "entry_hash": entry_hash,
        "kind": content.kind,
        # Derived, and stored so a statement can ask it (`claim_reviews.dismissed_on_line`): the
        # order of two dates is no comparison a query can make on text.
        "outdated": json.dumps(is_outdated(content)),
        "measured_at": content.measured_at,
        "diverges_since": content.diverges_since,
        "divergence": content.divergence.strip(),
        "code_committed_at": content.code_committed_at,
        "written_at": content.written_at,
        "verified_commit": content.check.commit,
        "verified_fingerprints": json.dumps(dict(sorted(content.check.fingerprints.items()))),
        "unresolved_names": json.dumps(list(content.check.unresolved_names)),
        "review_run": provenance.review_run,
        "model": provenance.model,
        "passes": json.dumps([dict(p) for p in provenance.passes]),
        "archived_at": "",
        "archive_reason": "",
        "checked_whole": "" if content.checked_whole is None else json.dumps(content.checked_whole),
        **_reading_state(content),
    }


def stored_grounds(grounds: Sequence[Ground]) -> tuple[str, bool]:
    """``grounds`` as a position keeps them (``grounds_json``), and whether some were left out.

    Whole grounds, in order, while they fit `GROUNDS_JSON_LIMIT`; the first that does not fit and
    every one after it are left out and the position says so. A quote is never cut in half: half a
    quote is a ground that is not in its source (R-KR-16).
    """
    kept: list[dict[str, str]] = []
    for ground in grounds:
        candidate = [*kept, {"source": ground.source, "ref": ground.ref, "quote": ground.quote}]
        if len(json.dumps(candidate)) > GROUNDS_JSON_LIMIT:
            return json.dumps(kept), True
        kept = candidate
    return json.dumps(kept), False


def _reading_state(content: ClaimContent) -> dict[str, str]:
    grounds, cut = stored_grounds(content.grounds)
    return {
        "checked_symbols": json.dumps(list(content.checked_symbols)),
        "grounds_json": grounds,
        "grounds_cut": json.dumps(cut or content.grounds_cut),
    }


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------------------
# Validation — pure, before any read
# ---------------------------------------------------------------------------


def invalid_reason(op: ClaimOp) -> str:
    """Why ``op`` cannot be applied as written, or "" — judged before the graph is read."""
    if op.op not in OP_KINDS:
        return f"unknown operation {op.op!r}"
    if not op.entry_fqn or not op.entry_hash_read:
        return "an operation names its entry and the content_hash the reviewer read"
    if op.op == "add" and op.claim_hash_read:
        return "an add writes a position the line does not hold, so it read no claim"
    if op.op != "add" and not op.claim_hash_read:
        return f"a {op.op} replaces the position it read, so it names that position's state_hash"
    if op.op == "retire":
        if op.content is not None:
            return "a retire archives the position as it stands; it carries no new content"
        if not op.reason.strip():
            return "a retire says why the claim was false since it was written (R-KR-26)"
    else:
        reason = _content_reason(op.content)
        if reason:
            return reason
    targets = _targets(op)
    if any(not t for t in targets) or len(targets) != len(set(targets)):
        return "every related claim is named once"
    if any(not d.wording.strip() for d in op.disputes):
        return "a dispute carries the wording of the contradiction (R-KR-31)"
    return ""


def _targets(op: ClaimOp) -> list[str]:
    return [
        *(s.claim_fqn for s in op.supersedes),
        *(s.claim_fqn for s in op.superseded_by),
        *(d.claim_fqn for d in op.disputes),
    ]


def _content_reason(content: ClaimContent | None) -> str:
    if content is None:
        return "an add or a change carries the claim's content"
    if not content.kind:
        # It may carry the code its entry was written on (KC-2.20, `claim_baselines`): what a later
        # move of that code is measured from. It finds nothing about the entry, so no mark.
        if content.diverges_since or content.divergence or content.measured_at:
            return "a position with no verdict carries no divergence or date"
        return ""
    if content.kind not in CLAIM_KINDS:
        return f"kind is one of {sorted(CLAIM_KINDS)}, not {content.kind!r}"
    if len(content.divergence.strip()) > MARK_WORDS_LIMIT:
        return f"a mark's words are at most {MARK_WORDS_LIMIT} characters"
    if content.kind == "measurement" and not content.measured_at:
        return "a measurement carries its date (R-KR-15)"
    if content.kind == "measurement" and (content.diverges_since or content.divergence):
        return "a measurement is not checked against code, so it never diverges (R-KR-15)"
    if content.diverges_since and not content.divergence.strip():
        return "a divergence says what the code does instead (R-KR-13, R-KR-14)"
    if content.divergence.strip() and not content.diverges_since:
        return "a divergence names the commit it was found at (diverges_since)"
    if not content.check.commit:
        return "a claim names the commit it was checked on"
    return ""


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

LINE_CYPHER = """
// claims:line
MATCH (b:Branch {fqn: $line_fqn})
RETURN b.status AS status, coalesce(b.incarnation, '1') AS incarnation
"""

CLAIM_CYPHER = """
// claims:state
MATCH (c:KnowledgeClaim {fqn: $claim_fqn})
RETURN properties(c) AS claim
"""

#: The claims an operation relates to, each with the line it is a position on. Read inside the
#: transaction, so a relation is judged against what it will be written beside; whether that line
#: is one the delta's line reaches is judged against the delta's distances, never sent along —
#: a line list is a parameter the size of the branch graph, and this runs once per operation.
TARGETS_CYPHER = """
// claims:targets
UNWIND $targets AS target
MATCH (c:KnowledgeClaim {fqn: target})-[on:CLAIMED_ON]->(b:Branch)
WHERE coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1')
OPTIONAL MATCH (c)-[back:SUPERSEDES]->(:KnowledgeClaim {entry_fqn: $entry_fqn})
WITH c, b, count(back) AS replaces_source
OPTIONAL MATCH (:KnowledgeClaim {entry_fqn: $entry_fqn})-[forth:SUPERSEDES]->(c)
RETURN c.fqn AS fqn, c.entry_fqn AS entry_fqn, b.fqn AS line_fqn,
       coalesce(c.archived_at, '') AS archived_at, replaces_source,
       count(forth) AS replaced_by_source
"""

WRITE_CLAIM_CYPHER = """
// claims:write
MATCH (k:KnowledgeEntry {fqn: $entry_fqn})
MATCH (b:Branch {fqn: $line_fqn})
MERGE (c:KnowledgeClaim {fqn: $claim_fqn})
ON CREATE SET c.created_at = $now
SET c += $state, c.project_id = $project_id, c.state_hash = $state_hash, c.updated_at = $now
SET c:Entity
""" + base_entity_mark("c") + """
MERGE (k)-[:HAS_CLAIM]->(c)
MERGE (c)-[on:CLAIMED_ON]->(b)
SET on.incarnation = $incarnation
RETURN c.fqn AS fqn
"""

#: A relation records the delta that made it, so undoing that delta removes exactly it; one that
#: already stands keeps the delta that made it first, and that verdict's words (KR-41). Two
#: statements, not one: an UNWIND over an empty list ends the statement, and the disputes after it
#: would never be written.
WRITE_SUPERSEDES_CYPHER = """
// claims:supersedes-write
MATCH (c:KnowledgeClaim {fqn: $claim_fqn})
UNWIND $rows AS row
MATCH (old:KnowledgeClaim {fqn: row.fqn})
MERGE (c)-[s:SUPERSEDES]->(old)
ON CREATE SET s.since_commit = row.since_commit, s.wording = row.wording, s.delta = $delta_fqn
RETURN count(s) AS written
"""

#: «Superseded by»: the edge leaves the replacing position and enters this one (R-KR-25).
WRITE_SUPERSEDED_BY_CYPHER = """
// claims:superseded-by-write
MATCH (c:KnowledgeClaim {fqn: $claim_fqn})
UNWIND $rows AS row
MATCH (newer:KnowledgeClaim {fqn: row.fqn})
MERGE (newer)-[s:SUPERSEDES]->(c)
ON CREATE SET s.since_commit = row.since_commit, s.wording = row.wording, s.delta = $delta_fqn
RETURN count(s) AS written
"""

WRITE_DISPUTES_CYPHER = """
// claims:disputes-write
MATCH (c:KnowledgeClaim {fqn: $claim_fqn})
UNWIND $rows AS row
MATCH (other:KnowledgeClaim {fqn: row.fqn})
MERGE (c)-[d:DISPUTES]->(other)
ON CREATE SET d.wording = row.wording, d.delta = $delta_fqn
RETURN count(d) AS written
"""

#: What a delta wrote, read back in one statement after the commit (R-KR-24).
READ_BACK_CYPHER = """
// claims:read-back
UNWIND $claim_fqns AS f
MATCH (c:KnowledgeClaim {fqn: f})
RETURN c.fqn AS fqn, c.state_hash AS state_hash
"""

WRITE_DELTA_CYPHER = """
// claims:journal
CREATE (d:ClaimDelta {fqn: $fqn})
SET d += $props
SET d:Entity
""" + base_entity_mark("d") + """
RETURN d.fqn AS fqn
"""


#: The code an entry was written on, as a position with no verdict (`claim_baselines`). A row that
#: read no position creates one; a row that read one rewrites it only while its ``state_hash`` is
#: still the one read — a verdict applied in between is never overwritten. No delta is written: the
#: position finds nothing about the entry, and the journal is the record of what review found.
WRITE_BASELINES_CYPHER = """
// claims:write-baselines
MATCH (b:Branch {fqn: $line_fqn})
UNWIND $rows AS row
MATCH (k:KnowledgeEntry {fqn: row.entry_fqn})
MERGE (c:KnowledgeClaim {fqn: row.claim_fqn})
ON CREATE SET c.created_at = $now, c.baseline_created = true
WITH b, k, c, row, coalesce(c.baseline_created, false) AS created
WHERE created OR (row.read_hash <> '' AND c.state_hash = row.read_hash)
SET c += row.state, c.project_id = $project_id, c.state_hash = row.state_hash,
    c.updated_at = $now, c.baseline_at = $now, c.baseline_files = row.files, c.baseline_wide = row.wide
REMOVE c.baseline_created
SET c:Entity
""" + base_entity_mark("c") + """
MERGE (k)-[:HAS_CLAIM]->(c)
MERGE (c)-[on:CLAIMED_ON]->(b)
SET on.incarnation = $incarnation
RETURN count(CASE WHEN created THEN 1 END) AS written, count(CASE WHEN NOT created THEN 1 END) AS rewritten
"""


@dataclass(frozen=True)
class BaselineRow:
    """One position to write as the code its entry was written on.

    ``read_hash`` is the ``state_hash`` of the position the caller read — "" when it read none.
    """

    entry_fqn: str
    entry_hash: str
    check: CodeCheck
    read_hash: str = ""
    #: The properties of a position read that a pair task wrote — its state is kept whole but for
    #: the check (and the entry hash it was reviewed on stays); empty for a position with no verdict.
    kept: Mapping[str, Any] = field(default_factory=dict)
    #: The measured files (`content_fingerprint`) the entry documented when this row was taken —
    #: kept on the position as ``baseline_files``, outside its state, so that a file measured only
    #: later is taken once (R-KR-56) and a file the line cannot measure is not asked for every pass.
    files: tuple[str, ...] = ()
    #: The whole parts of the code (R-KR-57) whose files measure an entry that names no code, as
    #: taken for this row — kept as ``baseline_wide``, outside the state like ``baseline_files``: a
    #: binding is walked once, and one with nothing to measure is not walked again every pass.
    wide: tuple[str, ...] = ()


async def write_baseline_positions(
    repo: Neo4jRepository,
    *,
    project_id: str,
    line_fqn: str,
    incarnation: str,
    rows: Sequence[BaselineRow],
) -> tuple[int, int]:
    """Write each row's position on the line — ``(written new, rewritten)``.

    A row whose position changed since it was read is left as it stands and counted in neither: the
    next pass reads it again.
    """
    if not rows:
        return 0, 0
    payload = []
    for row in rows:
        state = (
            {key: str(row.kept.get(key) or "") for key in _STATE_FIELDS} if row.kept
            else _content_state(
                row.entry_fqn, row.entry_hash, ClaimContent(kind="", check=row.check),
                Provenance(review_run="", model=""),
            )
        )
        state.update({
            "verified_commit": row.check.commit,
            "verified_fingerprints": json.dumps(dict(sorted(row.check.fingerprints.items()))),
            "unresolved_names": json.dumps(list(row.check.unresolved_names)),
        })
        payload.append({
            "entry_fqn": row.entry_fqn,
            "files": sorted(row.files),
            "wide": sorted(row.wide),
            "claim_fqn": claim_fqn_for(project_id, row.entry_fqn, line_fqn, incarnation),
            "read_hash": row.read_hash,
            "state": state,
            "state_hash": state_hash(state),
        })
    async with repo.write_transaction(CLAIM_LABEL) as tx:
        result = await tx.query(
            WRITE_BASELINES_CYPHER, line_fqn=line_fqn, rows=payload, project_id=project_id,
            incarnation=incarnation, now=_now(),
        )
    if not result:
        return 0, 0
    return int(result[0].get("written") or 0), int(result[0].get("rewritten") or 0)


async def apply_claim_delta(
    repo: Neo4jRepository,
    *,
    line: ReviewLine,
    ops: Sequence[ClaimOp],
    actor: str = "",
) -> DeltaOutcome:
    """Apply a reviewer's verdict on one line as a delta of claim operations (R-KR-21…24).

    One transaction for the whole delta; each operation is judged on its own and a refused one
    writes nothing. Refusals are answers, not exceptions: an entry edited since it was read, or a
    position changed since it was read, is reviewed again by the caller. ``actor`` is the person
    who applied it; "" — the applier, on its own.
    """
    line_fqn = branch_fqn(line.project_id, line.repo_id, line.branch)
    outcome = DeltaOutcome(line_fqn=line_fqn)
    valid: list[ClaimOp] = []
    seen: set[str] = set()
    for op in ops:
        reason = invalid_reason(op)
        if reason:
            outcome.refused.append(RefusedOp(op.entry_fqn, op.op, REFUSED_INVALID, reason))
        elif op.entry_fqn in seen:
            outcome.refused.append(RefusedOp(op.entry_fqn, op.op, REFUSED_DUPLICATE))
        else:
            seen.add(op.entry_fqn)
            valid.append(op)
    if not valid:
        return outcome

    line_rows = await repo.query(LINE_CYPHER, line_fqn=line_fqn)
    if not line_rows or line_rows[0].get("status") == "deleted":
        outcome.refused.extend(
            RefusedOp(op.entry_fqn, op.op, REFUSED_LINE_UNKNOWN, line_fqn) for op in valid
        )
        return outcome
    incarnation = str(line_rows[0].get("incarnation") or "1")
    view = await line_view(repo, line)

    expected: dict[str, str] = {}
    async with repo.write_transaction(CLAIM_LABEL, DELTA_LABEL) as tx:
        view = await with_entries(tx, view, valid)
        for op in valid:
            result = await _apply_one(
                tx, op=op, project_id=line.project_id, line_fqn=line_fqn,
                incarnation=incarnation, view=view, actor=actor,
            )
            if isinstance(result, RefusedOp):
                outcome.refused.append(result)
            else:
                applied, written_hash = result
                outcome.applied.append(applied)
                expected[applied.claim_fqn] = written_hash

    # R-KR-24: read back what was written and compare it with what was meant.
    if expected:
        rows = await repo.query(READ_BACK_CYPHER, claim_fqns=list(expected))
        stored = {str(row["fqn"]): str(row.get("state_hash") or "") for row in rows}
        outcome.mismatched.extend(
            claim_fqn for claim_fqn, written in expected.items() if stored.get(claim_fqn) != written
        )
    return outcome


async def _apply_one(
    tx: Any,  # noqa: ANN401 — the repository's transaction, narrowed to `query`
    *,
    op: ClaimOp,
    project_id: str,
    line_fqn: str,
    incarnation: str,
    view: LineView,
    actor: str,
) -> RefusedOp | tuple[AppliedOp, str]:
    entry = view.entries.get(op.entry_fqn)
    if entry is None:
        return RefusedOp(op.entry_fqn, op.op, REFUSED_ENTRY_MISSING)
    if entry.get("reviewable") is not True:
        return RefusedOp(op.entry_fqn, op.op, REFUSED_ENTRY_NOT_REVIEWABLE)
    if str(entry.get("content_hash") or "") != op.entry_hash_read:
        return RefusedOp(op.entry_fqn, op.op, REFUSED_ENTRY_CHANGED)

    claim_fqn = claim_fqn_for(project_id, op.entry_fqn, line_fqn, incarnation)
    rows = await tx.query(CLAIM_CYPHER, claim_fqn=claim_fqn)
    before: dict[str, Any] | None = dict(rows[0]["claim"]) if rows else None
    if str((before or {}).get("state_hash") or "") != op.claim_hash_read:
        return RefusedOp(op.entry_fqn, op.op, REFUSED_CLAIM_CHANGED)

    targets = _targets(op)
    if targets:
        refusal = await _targets_refusal(tx, op=op, targets=targets, hops=view.hops)
        if refusal:
            return RefusedOp(op.entry_fqn, op.op, REFUSED_TARGET_NOT_POSITION, refusal)

    if op.op == "retire" and before is not None:
        state = _state_of(before)
        state["entry_hash"] = op.entry_hash_read
        state["archived_at"] = _now()
        state["archive_reason"] = op.reason.strip()
    elif op.op != "retire" and op.content is not None:
        state = _content_state(op.entry_fqn, op.entry_hash_read, op.content, op.provenance)
    else:
        # Unreachable: `invalid_reason` and the compare-and-set above admit neither shape.
        return RefusedOp(op.entry_fqn, op.op, REFUSED_INVALID, "no state to write")
    written_hash = state_hash(state)
    now = _now()
    delta_fqn = f"{project_id}::claim-delta/{uuid.uuid4().hex}"
    await tx.query(
        WRITE_CLAIM_CYPHER, entry_fqn=op.entry_fqn, line_fqn=line_fqn, claim_fqn=claim_fqn,
        state=state, project_id=project_id, state_hash=written_hash, now=now,
        incarnation=incarnation,
    )
    await _write_relations(tx, op, claim_fqn, delta_fqn)
    await tx.query(WRITE_DELTA_CYPHER, fqn=delta_fqn, props={
        "project_id": project_id,
        "claim_fqn": claim_fqn,
        "entry_fqn": op.entry_fqn,
        "line_fqn": line_fqn,
        "incarnation": incarnation,
        "op": op.op,
        "before": json.dumps(_state_of(before)) if before else "",
        "after": json.dumps(state),
        "verdict": json.dumps(dict(op.verdict)),
        "evidence": json.dumps([dict(e) for e in op.evidence]),
        "entry_hash_read": op.entry_hash_read,
        "request_fqn": op.request_fqn,
        "applied_at": now,
        "applied_by": actor,
        "tier": op.tier,
        "undoes": "",
        "undone_at": "",
        "undone_by": "",
    })
    return AppliedOp(op.entry_fqn, op.op, claim_fqn, delta_fqn), written_hash


async def _write_relations(
    tx: Any,  # noqa: ANN401 — the repository's transaction, narrowed to `query`
    op: ClaimOp,
    claim_fqn: str,
    delta_fqn: str,
) -> None:
    """The relations ``op`` enters from the position it wrote — replaces, replaced by, disputes —
    each stamped with the delta that wrote it, so an undo can take exactly those back."""
    if op.supersedes:
        await tx.query(
            WRITE_SUPERSEDES_CYPHER, claim_fqn=claim_fqn, delta_fqn=delta_fqn,
            rows=[_supersession_row(s) for s in op.supersedes],
        )
    if op.superseded_by:
        await tx.query(
            WRITE_SUPERSEDED_BY_CYPHER, claim_fqn=claim_fqn, delta_fqn=delta_fqn,
            rows=[_supersession_row(s) for s in op.superseded_by],
        )
    if op.disputes:
        await tx.query(
            WRITE_DISPUTES_CYPHER, claim_fqn=claim_fqn, delta_fqn=delta_fqn,
            rows=[{"fqn": d.claim_fqn, "wording": d.wording.strip()} for d in op.disputes],
        )


def _supersession_row(supersession: Supersession) -> dict[str, str]:
    return {
        "fqn": supersession.claim_fqn, "since_commit": supersession.since_commit,
        "wording": supersession.wording.strip(),
    }


async def _targets_refusal(
    tx: Any,  # noqa: ANN401 — the repository's transaction, narrowed to `query`
    *,
    op: ClaimOp,
    targets: list[str],
    hops: Mapping[str, int],
) -> str:
    """Why a relation of ``op`` cannot stand on the delta's line, or ""."""
    rows = await tx.query(TARGETS_CYPHER, targets=targets, entry_fqn=op.entry_fqn)
    found = {str(row["fqn"]): row for row in rows if str(row.get("line_fqn") or "") in hops}
    replacing = {s.claim_fqn for s in op.superseded_by}
    for target in targets:
        row = found.get(target)
        if row is None:
            return f"{target} is not a position on a line this one reaches"
        if str(row.get("entry_fqn") or "") == op.entry_fqn:
            return f"{target} is this entry's own position; a line holds one position per entry"
        if row.get("archived_at"):
            return f"{target} is archived"
        if target in replacing:
            if int(row.get("replaced_by_source") or 0):
                return f"this entry already replaces {target}; the two would hide each other"
        elif int(row.get("replaces_source") or 0):
            return f"{target} already replaces this entry; the two would hide each other"
    # The target must be its entry's position HERE, not a farther line's that a nearer one
    # already replaced: a relation stands only between the positions a reader on this line sees.
    entries = {str(found[t]["entry_fqn"]) for t in targets}
    positions = await entry_positions(tx, sorted(entries), hops, narrow_in_store=False)
    for target in targets:
        position = positions.get(str(found[target]["entry_fqn"]))
        if position is None or position[0].fqn != target:
            return f"{target} is not its entry's position on this line"
    return ""


def _state_of(claim: Mapping[str, Any]) -> dict[str, str]:
    """A stored position's state, with what its verdict read (KR-10) — what the journal records."""
    return {key: str(claim.get(key) or "") for key in (*_STATE_FIELDS, *_READING_FIELDS)}


def _restored(before: Mapping[str, Any]) -> dict[str, Any]:
    """The state an undo writes back. A journal row written before KR-10 carries no reading: the
    position it restores read nothing, so the undone verdict's reading is cleared, not left beside
    a check it was never about."""
    return {**dict.fromkeys(_READING_FIELDS, ""), **before}


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------

DELTA_CYPHER = """
// claims:delta
MATCH (d:ClaimDelta {fqn: $delta_fqn})
RETURN properties(d) AS delta
"""

#: Another delta's relations into the position — an undo of an add would leave them dangling.
#: The relations THIS delta made into it («superseded by») go with it.
REFERENCED_CYPHER = """
// claims:referenced
MATCH (c:KnowledgeClaim {fqn: $claim_fqn})<-[r:SUPERSEDES|DISPUTES]-(:KnowledgeClaim)
WHERE coalesce(r.delta, '') <> $delta_fqn
RETURN count(r) AS references
"""

DELETE_CLAIM_CYPHER = """
// claims:delete
MATCH (c:KnowledgeClaim {fqn: $claim_fqn})
DETACH DELETE c
"""

#: The position as it was, without the relations the undone delta made — from it or into it.
RESTORE_CLAIM_CYPHER = """
// claims:restore
MATCH (c:KnowledgeClaim {fqn: $claim_fqn})
SET c += $state, c.state_hash = $state_hash, c.updated_at = $now
WITH c
OPTIONAL MATCH (c)-[r:SUPERSEDES|DISPUTES]-()
WHERE r.delta = $delta_fqn
DELETE r
"""

MARK_UNDONE_CYPHER = """
// claims:mark-undone
MATCH (d:ClaimDelta {fqn: $delta_fqn})
SET d.undone_at = $now, d.undone_by = $undone_by
"""

UNDO_REFUSED_UNKNOWN = "delta_unknown"
UNDO_REFUSED_ALREADY = "already_undone"
UNDO_REFUSED_AN_UNDO = "an_undo_is_not_undone"
UNDO_REFUSED_CHANGED = "claim_changed_since"
UNDO_REFUSED_REFERENCED = "claim_referenced"


@dataclass(frozen=True)
class UndoOutcome:
    delta_fqn: str
    undone_by: str = ""
    refused: str = ""


#: What an undo's journal row carries over from the row it reverses: the same position, line and
#: request — and the tier, because the row it reverses is the same work (KR-8).
_UNDO_CARRIES = (
    "project_id", "claim_fqn", "entry_fqn", "line_fqn", "incarnation", "request_fqn", "tier",
)


async def undo_claim_delta(
    repo: Neo4jRepository, *, project_id: str, delta_fqn: str, actor: str = "",
) -> UndoOutcome:
    """Apply the inverse of one delta (R-KR-21, R-KR-27): the position goes back to what it was.

    Refused when a later delta changed the position since — undo that one first — and, for an
    add, when another delta's claim now relates to the position it created. ``actor`` — who undid.
    """
    async with repo.write_transaction(DELTA_LABEL) as tx:
        rows = await tx.query(DELTA_CYPHER, delta_fqn=delta_fqn)
        delta = dict(rows[0]["delta"]) if rows else {}
        if not delta or delta.get("project_id") != project_id:
            return UndoOutcome(delta_fqn, refused=UNDO_REFUSED_UNKNOWN)
        if delta.get("undone_at"):
            return UndoOutcome(delta_fqn, refused=UNDO_REFUSED_ALREADY)
        if delta.get("undoes"):
            return UndoOutcome(delta_fqn, refused=UNDO_REFUSED_AN_UNDO)
        claim_fqn = str(delta["claim_fqn"])
        after = json.loads(str(delta.get("after") or "{}"))
        before = json.loads(str(delta.get("before") or "{}")) or None
        current = await tx.query(CLAIM_CYPHER, claim_fqn=claim_fqn)
        current_hash = str(current[0]["claim"].get("state_hash") or "") if current else ""
        if current_hash != state_hash(after):
            return UndoOutcome(delta_fqn, refused=UNDO_REFUSED_CHANGED)
        now = _now()
        if before is None:
            references = await tx.query(REFERENCED_CYPHER, claim_fqn=claim_fqn, delta_fqn=delta_fqn)
            if references and int(references[0].get("references") or 0):
                return UndoOutcome(delta_fqn, refused=UNDO_REFUSED_REFERENCED)
            await tx.query(DELETE_CLAIM_CYPHER, claim_fqn=claim_fqn)
        else:
            await tx.query(
                RESTORE_CLAIM_CYPHER, claim_fqn=claim_fqn, state=_restored(before),
                state_hash=state_hash(before), now=now, delta_fqn=delta_fqn,
            )
        undo_fqn = f"{project_id}::claim-delta/{uuid.uuid4().hex}"
        await tx.query(WRITE_DELTA_CYPHER, fqn=undo_fqn, props={
            **{key: delta.get(key, "") for key in _UNDO_CARRIES},
            "op": "undo",
            "before": json.dumps(after),
            "after": json.dumps(before) if before else "",
            "verdict": "{}",
            "evidence": "[]",
            "entry_hash_read": "",
            "applied_at": now,
            "applied_by": actor,
            "undoes": delta_fqn,
            "undone_at": "",
            "undone_by": "",
        })
        await tx.query(MARK_UNDONE_CYPHER, delta_fqn=delta_fqn, now=now, undone_by=undo_fqn)
    return UndoOutcome(delta_fqn, undone_by=undo_fqn)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

#: Every position the entries hold, on the given lines when a list is given. The incarnation clause
#: is the one every anchor read carries (`visibility._ADMISSIBLE_ANCHOR`): a position written
#: before the line's name was reused belongs to the dead line. The line list only narrows what the
#: store sends back; which line counts is decided by `_choose_positions` either way.
POSITIONS_CYPHER = """
// claims:positions
MATCH (k:KnowledgeEntry)-[:HAS_CLAIM]->(c:KnowledgeClaim)-[on:CLAIMED_ON]->(b:Branch)
WHERE k.fqn IN $entry_fqns AND ($line_fqns IS NULL OR b.fqn IN $line_fqns)
  AND coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1')
RETURN k.fqn AS entry_fqn, b.fqn AS line_fqn, properties(c) AS claim
"""

#: The claims related to the given ones, either way round, on the given lines.
RELATIONS_CYPHER = """
// claims:relations
UNWIND $claim_fqns AS f
MATCH (c:KnowledgeClaim {fqn: f})-[r:SUPERSEDES|DISPUTES]-(o:KnowledgeClaim)-[on:CLAIMED_ON]->(b:Branch)
WHERE b.fqn IN $line_fqns AND coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1')
RETURN f AS fqn, type(r) AS relation, startNode(r) = c AS outgoing,
       coalesce(r.since_commit, '') AS since_commit, coalesce(r.wording, '') AS wording,
       b.fqn AS line_fqn, properties(o) AS other
"""


async def claims_for_reader(
    repo: Neo4jRepository,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    entry_fqns: Sequence[str],
    hops: Mapping[str, int] | None = None,
) -> dict[str, ReaderClaim]:
    """Each entry's position as a reader on ``branch`` sees it (ADR-195 §7).

    Every asked entry is in the answer; one no reachable line holds a position for is
    ``unchecked``. See the module docstring for what decides between positions. ``hops`` is the
    reader's lines (`visibility.reader_lines`) when the caller has already walked them: on a base
    line with every branch merged into it the walk is a second of work, and a caller that needs the
    lines too should not pay it twice.
    """
    wanted = list(dict.fromkeys(fqn for fqn in entry_fqns if fqn))
    if not wanted:
        return {}
    if hops is None:
        hops = await visibility.reader_lines(
            repo, project_id=project_id, repo_id=repo_id, branch=branch,
        )
    positions = await entry_positions(repo, wanted, hops) if hops else {}
    relations = await _relation_rows(repo, [claim.fqn for claim, _ in positions.values()], hops)
    others = sorted({
        str(row["other"].get("entry_fqn") or "") for row in relations
    } - set(positions) - {""})
    every = {**(await entry_positions(repo, others, hops) if others else {}), **positions}
    return reader_claims(wanted, positions, relations, {claim.fqn for claim, _ in every.values()})


def reader_claims(
    wanted: Sequence[str],
    positions: Mapping[str, tuple[StoredClaim, int]],
    relation_rows: Sequence[Mapping[str, Any]],
    effective: Collection[str],
) -> dict[str, ReaderClaim]:
    """Each wanted entry's standing, from its position and the relations read around it.

    ``effective`` is the set of claim FQNs that ARE their entries' positions for this reader: a
    relation stands only between two of them, and never from an archived claim. Linear in entries
    plus relations — the rows are grouped by the position they were read for, once.
    """
    by_claim: dict[str, list[Mapping[str, Any]]] = {}
    for row in relation_rows:
        by_claim.setdefault(str(row["fqn"]), []).append(row)

    answer: dict[str, ReaderClaim] = {}
    for entry_fqn in wanted:
        position = positions.get(entry_fqn)
        if position is None:
            answer[entry_fqn] = ReaderClaim(entry_fqn, "unchecked")
            continue
        claim, distance = position
        superseded_by: list[Relation] = []
        replaces: list[Relation] = []
        disputes: list[Relation] = []
        for row in by_claim.get(claim.fqn, ()):
            other = stored_claim(row["other"], str(row["line_fqn"]))
            if other.fqn not in effective:
                continue
            if row["relation"] == "DISPUTES":
                if claim.archived_at or other.archived_at:
                    continue
            elif (claim if row["outgoing"] else other).archived_at:
                continue
            relation = Relation(other, str(row["since_commit"]), str(row["wording"]))
            if row["relation"] == "DISPUTES":
                disputes.append(relation)
            elif row["outgoing"]:
                replaces.append(relation)
            else:
                superseded_by.append(relation)
        standing: Standing = (
            "archived" if claim.archived_at else "superseded" if superseded_by else "current"
        )
        answer[entry_fqn] = ReaderClaim(
            entry_fqn, standing, claim, distance,
            superseded_by=tuple(superseded_by), replaces=tuple(replaces), disputes=tuple(disputes),
        )
    return answer


async def entry_positions(
    runner: Any,  # noqa: ANN401 — the repository or a transaction of it
    entry_fqns: list[str],
    hops: Mapping[str, int],
    *,
    narrow_in_store: bool = True,
) -> dict[str, tuple[StoredClaim, int]]:
    """Each entry's position among ``hops``: the nearest line, then the latest verdict.

    ``narrow_in_store`` sends the line list with the query, once — right for a read over many
    entries. A caller asking about one entry per operation passes False: the entry's positions on
    every line are few, and the list is the size of the branch graph.
    """
    rows = await runner.query(
        POSITIONS_CYPHER, entry_fqns=entry_fqns,
        line_fqns=sorted(hops) if narrow_in_store else None,
    )
    return _choose_positions(rows, hops)


def _choose_positions(
    rows: Sequence[Mapping[str, Any]], hops: Mapping[str, int],
) -> dict[str, tuple[StoredClaim, int]]:
    """The rule, in one place: a position on a line the reader does not reach does not exist for
    it; among the rest the nearest line wins, then the latest verdict."""
    best: dict[str, tuple[StoredClaim, int]] = {}
    for row in rows:
        line_fqn = str(row["line_fqn"])
        if line_fqn not in hops:
            continue
        claim = stored_claim(row["claim"], line_fqn)
        distance = hops[line_fqn]
        current = best.get(claim.entry_fqn)
        if current is None or _nearer(claim, distance, *current):
            best[claim.entry_fqn] = (claim, distance)
    return best


def _nearer(claim: StoredClaim, distance: int, other: StoredClaim, other_distance: int) -> bool:
    if distance != other_distance:
        return distance < other_distance
    if claim.updated_at != other.updated_at:
        return claim.updated_at > other.updated_at
    return claim.fqn < other.fqn


async def _relation_rows(
    repo: Neo4jRepository, claim_fqns: list[str], hops: Mapping[str, int],
) -> list[dict[str, Any]]:
    if not claim_fqns:
        return []
    return await repo.query(RELATIONS_CYPHER, claim_fqns=claim_fqns, line_fqns=sorted(hops))


def stored_claim(props: Mapping[str, Any], line_fqn: str) -> StoredClaim:
    def text(key: str) -> str:
        return str(props.get(key) or "")

    return StoredClaim(
        fqn=text("fqn"),
        entry_fqn=text("entry_fqn"),
        line_fqn=line_fqn,
        kind=text("kind"),
        entry_hash=text("entry_hash"),
        outdated=text("outdated").lower() == "true",
        check=_stored_check(props),
        measured_at=text("measured_at"),
        diverges_since=text("diverges_since"),
        divergence=text("divergence"),
        code_committed_at=text("code_committed_at"),
        written_at=text("written_at"),
        archived_at=text("archived_at"),
        archive_reason=text("archive_reason"),
        provenance=Provenance(
            review_run=text("review_run"),
            model=text("model"),
            passes=tuple(json.loads(text("passes") or "[]")),
        ),
        state_hash=text("state_hash"),
        updated_at=text("updated_at"),
        checked_whole=stored_flag(props.get("checked_whole")),
        **_stored_reading(props),
    )


def content_of(claim: StoredClaim) -> ClaimContent:
    """A stored position's content, to write it again — with a relation added (a pair verdict), or on
    a new commit (a carried verdict, KR-12) — with what the code verdict under it read (KR-10): a
    pair verdict reads no code, and its grounds are not about it."""
    return ClaimContent(
        kind=claim.kind,  # type: ignore[arg-type] — written by `apply_claim_delta`, which judged it
        check=claim.check, measured_at=claim.measured_at, diverges_since=claim.diverges_since,
        divergence=claim.divergence, code_committed_at=claim.code_committed_at,
        written_at=claim.written_at, checked_whole=claim.checked_whole,
        checked_symbols=claim.checked_symbols, grounds=claim.grounds, grounds_cut=claim.grounds_cut,
    )


def _stored_check(props: Mapping[str, Any]) -> CodeCheck:
    return CodeCheck(
        commit=str(props.get("verified_commit") or ""),
        fingerprints=json.loads(str(props.get("verified_fingerprints") or "{}")),
        unresolved_names=tuple(json.loads(str(props.get("unresolved_names") or "[]"))),
    )


def _stored_reading(props: Mapping[str, Any]) -> dict[str, Any]:
    """What a stored position's verdict read (KR-10), as `StoredClaim` holds it — nothing, and not
    cut, on a position written before it was kept."""
    grounds = json.loads(str(props.get("grounds_json") or "[]"))
    return {
        "checked_symbols": tuple(str(s) for s in json.loads(str(props.get("checked_symbols") or "[]"))),
        "grounds": tuple(
            Ground(str(g.get("source") or ""), str(g.get("ref") or ""), str(g.get("quote") or ""))
            for g in grounds if isinstance(g, dict)
        ),
        "grounds_cut": stored_flag(props.get("grounds_cut")) is True,
    }


def stored_flag(value: object) -> bool | None:
    """A boolean property as the store holds it — "true" / "false" text, or a Neo4j BOOLEAN — read
    by comparison; absent or empty is unknown, not false."""
    if value is None or value == "":
        return None
    return str(value).lower() == "true"


# ---------------------------------------------------------------------------
# The label a reader is given
# ---------------------------------------------------------------------------


def code_checks_kind(kind: str) -> bool:
    """Whether a position of this kind is measured against the line's code at all (R-KR-58, KR-7).

    One rule, read by every detection of the sweep and by the closing of what earlier passes raised,
    so the two cannot answer differently. True for a position with no kind (``""``): that is the code
    an entry was WRITTEN on (detection 0, KC-2.20) or a pair task's position, and the first check —
    which is also what says the kind — is exactly the comparison this allows.
    """
    return kind not in KINDS_NOT_CHECKED_BY_CODE


def checked_on_code(claim: StoredClaim) -> bool:
    """A review judged what the entry says against code: the position has a kind. One without only
    records the code the entry was written on (detection 0) or what a pair said of its relations —
    there is no verdict a line's code could contradict, and a reader is told so
    (``not_checked_on_code``). A statement asks it as ``coalesce(c.kind, '') <> ''``
    (`claim_reviews.borrowed_unchecked`)."""
    return bool(claim.kind)


def label_for(
    reader_claim: ReaderClaim,
    line_fingerprints: Mapping[str, str | None],
    *,
    entry_hash_now: str | None = None,
) -> ClaimLabel:
    """What the reader is told about an entry's position (R-KR-28…30) — never stored.

    ``line_fingerprints`` is `fingerprints_on_line` for the reader's line: an identity missing
    from it is gone from the reader's code, and one mapped to None is there but unmeasured.
    Either way the reader's code cannot be shown to be the code the claim was checked on.
    ``entry_hash_now`` is the entry's ``content_hash`` as the reader gets it: a label set on
    another text says so (``of_earlier_text``).
    """
    claim = reader_claim.claim
    if reader_claim.standing == "unchecked" or claim is None:
        return ClaimLabel("not_yet_verified")
    label = _label(reader_claim, claim, line_fingerprints)
    if entry_hash_now is None:
        return label
    return replace(label, of_earlier_text=claim.entry_hash != entry_hash_now)


def _label(
    reader_claim: ReaderClaim, claim: StoredClaim, line_fingerprints: Mapping[str, str | None],
) -> ClaimLabel:
    if reader_claim.standing == "archived":
        return ClaimLabel("archived", archive_reason=claim.archive_reason)
    if reader_claim.standing == "superseded":
        return ClaimLabel("superseded")
    if not checked_on_code(claim):
        return ClaimLabel("not_checked_on_code")
    if claim.kind == "measurement":
        return ClaimLabel("measured", measured_at=claim.measured_at)
    compared = _compared(claim.check, line_fingerprints)
    if claim.diverges_since:
        # A mark stays a mark on other code (KC-2.19): the reader is told it was set on code that
        # differs from its own (``differs``), not told the entry was merely checked elsewhere.
        predates = code_predates_claim(claim.code_committed_at, claim.written_at)
        outdated = claim.kind == "code_description" and predates is False
        return replace(
            compared, kind="outdated" if outdated else "code_diverges", commit=claim.diverges_since,
            divergence=claim.divergence, code_predates_entry=False if outdated else predates,
        )
    if compared.differs:
        return replace(compared, kind="verified_on_other_code", comparable=None)
    return replace(compared, kind="check_pending" if compared.pending else "verified_on_code")


def _compared(check: CodeCheck, line_fingerprints: Mapping[str, str | None]) -> ClaimLabel:
    """What comparing ``check`` with a reader's code found, as every label of a code check carries it.

    Only MEASURED code can differ: an identity whose fingerprint was never read (`UNKNOWN_FINGERPRINT`,
    KR-14) is ``pending`` — not compared — and never counted as code that moved.
    """
    pending = tuple(sorted(i for i, fp in check.fingerprints.items() if fp == UNKNOWN_FINGERPRINT))
    differs = tuple(sorted(
        identity for identity, fingerprint in check.fingerprints.items()
        if fingerprint != UNKNOWN_FINGERPRINT and line_fingerprints.get(identity) != fingerprint
    ))
    return ClaimLabel(
        "verified_on_code", commit=check.commit, comparable=bool(check.fingerprints), differs=differs,
        pending=pending, measured=len(check.fingerprints) - len(pending),
    )


def compared_identities(reader_claims: Iterable[ReaderClaim]) -> list[str]:
    """Every identity the labels of these claims compare — what to ask `fingerprints_on_line`."""
    return sorted({
        identity
        for reader_claim in reader_claims
        if reader_claim.claim is not None
        for identity in reader_claim.claim.check.fingerprints
    })


# ---------------------------------------------------------------------------
# The code on a line: fingerprints and names
# ---------------------------------------------------------------------------

#: The layers a line reads that hold any node — every line merged into the reader's sits in its
#: layer order, and most of their overlays were never built or were torn down. Asked of the
#: project index once per layer, stopping at the first node.
POPULATED_LAYERS_CYPHER = """
// claims:populated-layers
UNWIND $scopes AS scope
WITH scope WHERE EXISTS { MATCH (n:Entity) WHERE n.project_id = scope }
RETURN scope
"""

#: FQNs per statement of a node read — the read is per (layer, identity), and a line's code is
#: asked about every identity a sweep's positions name.
NODES_STATEMENT_FQNS = 10_000
#: Bindings to a whole part of the code walked to their files per statement (`stand_in_code`).
STAND_IN_ROOTS_PER_STATEMENT = 500


async def line_layers(
    repo: Neo4jRepository,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    task_id: str = "",
) -> list[str]:
    """The scopes a reader on ``branch`` reads code from, in order, that hold anything at all.

    `visibility.read_layers` names an overlay for every line on the reader's line of descent — not
    the branches merged into them, whose code their target holds. An overlay that holds no node
    answers nothing, so it is dropped first; the base always stays. (Before merged lines left the
    layers, a base line carried every branch ever merged into it: 25 991 lines by 2 520 identities
    at ten times the largest measured project was 65 million addresses.)
    """
    scopes = [layer.scope for layer in await visibility.read_layers(
        repo, project_id=project_id, repo_id=repo_id, branch=branch, task_id=task_id,
    )]
    overlays = scopes[1:]
    if not overlays:
        return scopes
    populated = {
        str(row["scope"]) for row in await repo.query(POPULATED_LAYERS_CYPHER, scopes=overlays)
    }
    return [scopes[0], *(scope for scope in overlays if scope in populated)]


#: A symbol's fingerprint is its own code (`ast_fingerprint` on a function or a class); a file's is
#: its whole text — `content_fingerprint` on a file no parser reads (R-KR-56), `file_fingerprint` on
#: every text file (the inventory writes both, the same value, KC-2.22). Reading a file's fingerprint
#: here does not put a parsed file in a position: which code a position holds is `fine_bound`'s and
#: `stand_in_code`'s to say, and a parsed file is there only as the stand-in of an entry that names
#: no code (R-KR-57). A file's place is its own path.
NODES_CYPHER = f"""
// claims:nodes-on-layers
MATCH (n:Entity) WHERE n.fqn IN $fqns
RETURN n.fqn AS fqn, coalesce(n.file_path, n.path) AS file_path,
       coalesce(n.ast_fingerprint, n.content_fingerprint, n.file_fingerprint) AS fingerprint,
       n.name AS name, n.start_line AS start_line, n.end_line AS end_line,
       {node_type_expr("n")} AS kind,
       toLower(toString(coalesce(n.overlay_stub, ''))) = 'true' AS stub
"""


@dataclass(frozen=True)
class LineSymbol:
    """A symbol as one line has it: where it is and the fingerprint of its own code."""

    identity: str
    name: str
    kind: str
    file_path: str
    start_line: int | None
    end_line: int | None
    #: None — present and never measured (written before the stamp).
    fingerprint: str | None


def _line_number(value: object) -> int | None:
    """A stored line number, or None — some writers keep numbers as text."""
    try:
        return int(str(value)) if value is not None and str(value).strip() else None
    except ValueError:
        return None


async def fingerprints_on_line(
    repo: Neo4jRepository,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    identities: Sequence[str],
    task_id: str = "",
    layers: Sequence[str] | None = None,
) -> dict[str, str | None]:
    """The ``ast_fingerprint`` of each symbol as the line has it — `symbols_on_line`, projected.

    An identity absent from the answer is absent from the line's code; one mapped to None is
    there but unmeasured (written before the stamp). ``layers`` — the line's `line_layers`, when the
    caller already read them for this pass.
    """
    symbols = await symbols_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch, identities=identities,
        task_id=task_id, layers=layers,
    )
    return {identity: symbol.fingerprint for identity, symbol in symbols.items()}


async def symbols_on_line(
    repo: Neo4jRepository,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    identities: Sequence[str],
    task_id: str = "",
    layers: Sequence[str] | None = None,
) -> dict[str, LineSymbol]:
    """Each symbol as the line has it — its place and the fingerprint of its own code.

    An identity absent from the answer is absent from the line's code. The layer that answers for
    a symbol is the one that answers for its FILE — the reader's layer order, an overlay over the
    base (`visibility.read_layers`) — so a symbol removed from a file the branch changed is absent
    even though the base still holds it, and a symbol the branch moved is read where the branch
    put it.
    """
    wanted = list(dict.fromkeys(i for i in identities if i))
    if not wanted:
        return {}
    layers = list(layers) if layers is not None else await line_layers(
        repo, project_id=project_id, repo_id=repo_id, branch=branch, task_id=task_id,
    )
    addresses = {f"{layer}::{identity}": (layer, identity) for layer in layers for identity in wanted}
    keys = list(addresses)
    rows: list[dict[str, Any]] = []
    for start in range(0, len(keys), NODES_STATEMENT_FQNS):
        rows.extend(await repo.query(NODES_CYPHER, fqns=keys[start:start + NODES_STATEMENT_FQNS]))
    by_identity: dict[str, dict[str, Mapping[str, Any]]] = {}
    for row in rows:
        layer, identity = addresses[str(row["fqn"])]
        if not row.get("stub"):
            by_identity.setdefault(identity, {})[layer] = row
    paths = {
        identity: str(rows_by_layer[_last(layers, rows_by_layer)].get("file_path") or "")
        for identity, rows_by_layer in by_identity.items()
    }
    owners = await anchors_for_paths(repo, sorted({p for p in paths.values() if p}), layers)
    answer: dict[str, LineSymbol] = {}
    for identity, rows_by_layer in by_identity.items():
        files = owners.get(paths[identity])
        owner = files[-1].layer if files else _last(layers, rows_by_layer)
        row = rows_by_layer.get(owner)
        if row is not None:
            fingerprint = row.get("fingerprint")
            answer[identity] = LineSymbol(
                identity=identity,
                name=str(row.get("name") or ""),
                kind=str(row.get("kind") or ""),
                file_path=str(row.get("file_path") or ""),
                start_line=_line_number(row.get("start_line")),
                end_line=_line_number(row.get("end_line")),
                fingerprint=str(fingerprint) if fingerprint else None,
            )
    return answer


def _last(layers: list[str], present: Mapping[str, Any]) -> str:
    return next(layer for layer in reversed(layers) if layer in present)


_BACKTICKED = re.compile(r"`([^`\n]{1,200})`")
_CODE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
#: A word with a slash in it is a path, and its segments are directories, not names.
_PATH_LIKE = re.compile(r"\S*/\S*")


def names_in_text(text: str) -> tuple[str, ...]:
    """The code names a claim's text uses: what it puts in backticks, then every identifier-shaped
    word of the prose around them (`subject_terms`' rule — snake_case, camelCase, PascalCase).
    A path names a file, and neither it nor its segments are taken."""
    names: dict[str, None] = {}
    for span in _BACKTICKED.findall(text or ""):
        match = _CODE_NAME.match(span.strip())
        if match and "/" not in span:
            names[match.group(0)] = None
    prose = _PATH_LIKE.sub(" ", _BACKTICKED.sub(" ", text or ""))
    for term in subject_terms_ranked(prose, limit=len(prose)):
        if _CODE_NAME.fullmatch(term.term):
            names[term.term] = None
    return tuple(names)


#: Symbols by name within the line's layers, through the (project_id, name) index of each label.
SYMBOLS_BY_NAME_CYPHER = {
    label: f"""
// claims:symbols-by-name
MATCH (n:{label}) USING INDEX n:{label}(project_id, name)
WHERE n.project_id IN $layers AND n.name IN $names
RETURN n.fqn AS fqn, n.project_id AS layer, n.name AS name,
       toLower(toString(coalesce(n.overlay_stub, ''))) = 'true' AS stub
"""
    for label in ("Function", "Class")
}


async def resolve_names_on_line(
    repo: Neo4jRepository,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    names: Sequence[str],
    task_id: str = "",
    layers: Sequence[str] | None = None,
) -> NameResolution:
    """Which function or class each name means on the line — one, several, or none. ``layers`` —
    the line's `line_layers`, when the caller already read them for this pass."""
    wanted = list(dict.fromkeys(n for n in names if n))
    if not wanted:
        return NameResolution({}, {}, ())
    layers = list(layers) if layers is not None else await line_layers(
        repo, project_id=project_id, repo_id=repo_id, branch=branch, task_id=task_id,
    )
    last = {name: name.rsplit(".", 1)[-1] for name in wanted}
    rows: list[dict[str, Any]] = []
    for cypher in SYMBOLS_BY_NAME_CYPHER.values():
        rows.extend(await repo.query(cypher, layers=layers, names=sorted(set(last.values()))))
    candidates: dict[str, set[str]] = {name: set() for name in wanted}
    for row in rows:
        if row.get("stub"):
            continue
        identity = entity_identity(str(row["fqn"]), str(row["layer"]))
        for name in wanted:
            if last[name] == row.get("name") and _tail_matches(identity, name):
                candidates[name].add(identity)
    resolved = {name: next(iter(ids)) for name, ids in candidates.items() if len(ids) == 1}
    ambiguous = {name: tuple(sorted(ids)) for name, ids in candidates.items() if len(ids) > 1}
    unresolved = tuple(name for name, ids in candidates.items() if not ids)
    return NameResolution(resolved, ambiguous, unresolved)


def _tail_matches(identity: str, name: str) -> bool:
    return "." not in name or re.search(rf"(?:^|[./#:]){re.escape(name)}$", identity) is not None


#: How a file's identity begins (`file/<repo>/<path>`): a file is measured whole and has no name a
#: claim's text resolves to — names resolve to functions and classes only.
_FILE_IDENTITY = "file/"
#: A name a reviewer gives a FILE it read: a name with an extension, or a path to one
#: (`nginx-server-common.conf`, `ui/nginx-server-common.conf`) — KR-12.
_FILE_NAME = re.compile(r"(?:[^\s/]+/)*[^\s/]+\.[A-Za-z0-9]+")


def _symbol_name(identity: str) -> str:
    """A symbol's name as its identity spells it: the last segment, without the ``@<hash>`` an
    overloaded function carries. Equal to the node's ``name`` for every Function and Class of
    ai_council (52 k) and of a Java project (90 k), measured 2026-10-22."""
    return re.split(r"[./#:]", identity)[-1].split("@", 1)[0]


def named_identities(names: Iterable[str], identities: Iterable[str]) -> tuple[str, ...]:
    """The identities among ``identities`` — a check's — that the code names in ``names`` mean (KR-10).

    The rule `resolve_names_on_line` resolves a name by: `names_in_text` reads the names, a name
    means a symbol whose name is the name's last segment, and a dotted name must match the identity's
    tail (`_tail_matches`). It is read off the check itself rather than the graph: the check already
    holds every name its verdict's text resolved to (`code_check_on_line`), so no store is asked.

    A FILE name is the one exception (KR-12): a name with an extension, or a path to one, means the
    check's file identity whose path it is or ends — the files a check holds are exactly those no
    parser reads and the stand-ins of a whole part (R-KR-56, R-KR-57), which is what reviewers name
    (`nginx-server-common.conf`, `docker-compose.yml`). Two files ending in the name mean neither; no
    file at all, and the name is read as a symbol's, as before.

    What it does not do: read a path without an extension as a file (`branches/sync location
    block` stays unresolved, as on the line); and it cannot say what a name meant when the check does
    not hold it (unresolved, ambiguous, or absent on the line — those are the check's
    ``unresolved_names``).
    """
    held = list(dict.fromkeys(identities))
    files = {name: _files_named(name, held) for name in names if _FILE_NAME.fullmatch(name)}
    wanted = names_in_text(" ".join(f"`{name}`" for name in names if name and not files.get(name)))
    return tuple(sorted({
        *(found[0] for found in files.values() if len(found) == 1),
        *(identity for identity in held
          if not identity.startswith(_FILE_IDENTITY)
          and any(_symbol_name(identity) == name.rsplit(".", 1)[-1] and _tail_matches(identity, name)
                  for name in wanted)),
    }))


def _files_named(name: str, identities: Sequence[str]) -> tuple[str, ...]:
    """The file identities among ``identities`` whose path is ``name`` or ends in ``/<name>``."""
    return tuple(
        identity for identity in identities
        if identity.startswith(_FILE_IDENTITY)
        and ((path := identity.split("/", 2)[-1]) == name or path.endswith(f"/{name}"))
    )



def fine_bound(alias: str) -> str:
    """Cypher: a node an entry is bound to that is code measured on its own — a function, a class, a
    file no parser reads (R-KR-56). An entry is measured by the finest code it names (R-KR-02)."""
    return f"({alias}:Function OR {alias}:Class OR ({alias}:File AND {alias}.content_fingerprint IS NOT NULL))"


def whole_part_bound(alias: str) -> str:
    """Cypher: a node an entry is bound to that is a whole part of the code — a source file a parser
    reads into symbols, a module, a directory, a package (R-KR-57). It measures the entry only when
    the entry names no code (`stand_in_code`)."""
    return (
        f"(({alias}:File AND {alias}.content_fingerprint IS NULL) OR {alias}:CodeModule "
        f"OR {alias}:CodePackage OR {alias}:Directory)"
    )


#: The files one entry's stand-in holds at most (R-KR-57). The largest binding measured on the stand
#: has 522 files under it (2026-10-09, `tests/scale_profile.WHOLE_PART_FILES_PER_ENTRY_MAX`); a
#: binding to a repository's root would be every file it has. The first files by FQN are measured,
#: the rest are not — said in the graph-service log, with the entry and the count.
WIDE_FILES_PER_ENTRY = 2_000


async def stand_in_code(
    repo: Neo4jRepository,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    roots: Mapping[str, Sequence[str]],
    layers: Sequence[str] | None = None,
) -> dict[str, dict[str, str]]:
    """What measures each entry that names no code (R-KR-57): the files under the whole parts of the
    code it is bound to — ``roots``, base FQNs per entry — with their fingerprints on the line.

    What it does not do: see a file added under a directory on a branch only (the base tree is
    walked; "more in the code than in the text" is no staleness, R-KR-10), measure a file with no
    text (`file_fingerprint` is written for text files only), or measure more than
    `WIDE_FILES_PER_ENTRY` files of one entry.
    """
    wanted = sorted({root for found in roots.values() for root in found if root})
    if not wanted:
        return {}
    under: dict[str, list[str]] = {}
    totals: dict[str, int] = {}
    for start in range(0, len(wanted), STAND_IN_ROOTS_PER_STATEMENT):
        for row in await repo.query(
            FILES_UNDER_CYPHER, roots=wanted[start:start + STAND_IN_ROOTS_PER_STATEMENT],
            cap=WIDE_FILES_PER_ENTRY,
        ):
            under[str(row["root"])] = [str(f) for f in row.get("files") or ()]
            totals[str(row["root"])] = int(row.get("total") or 0)
    files: dict[str, list[str]] = {}
    for entry, found in roots.items():
        union = sorted({entity_identity(f, project_id) for root in found for f in under.get(root, ())})
        if len(union) >= WIDE_FILES_PER_ENTRY or any(totals.get(r, 0) > WIDE_FILES_PER_ENTRY for r in found):
            logger.warning(
                "claims: the stand-in of %s measures its first %d files; its bindings hold %d",
                entry, WIDE_FILES_PER_ENTRY, sum(totals.get(r, 0) for r in found),
            )
        files[entry] = union[:WIDE_FILES_PER_ENTRY]
    present = await fingerprints_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch,
        identities=sorted({i for found in files.values() for i in found}), layers=layers,
    )
    return {entry: {i: fp for i in found if (fp := present.get(i))} for entry, found in files.items()}


async def code_check_on_line(
    repo: Neo4jRepository,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    commit: str,
    text: str,
    anchors: Sequence[str] = (),
    wide: Sequence[str] = (),
    task_id: str = "",
) -> CodeCheck:
    """What a claim with this text is checked against on the line: its anchors and the symbols
    its names resolve to, with their fingerprints there — or, when that is nothing, the files under
    ``wide``, the whole parts of the code the entry is bound to (base FQNs, R-KR-57).

    A name that resolves to nothing, to several symbols, or to a symbol the line no longer holds
    is unresolved; a symbol present but unmeasured is left out of the comparison rather than
    compared as absent.
    """
    resolution = await resolve_names_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch,
        names=names_in_text(text), task_id=task_id,
    )
    identities = list(dict.fromkeys([*anchors, *resolution.resolved.values()]))
    present = await fingerprints_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch,
        identities=identities, task_id=task_id,
    )
    unresolved = [
        *resolution.unresolved,
        *resolution.ambiguous,
        *(name for name, identity in resolution.resolved.items() if identity not in present),
    ]
    fingerprints = {identity: fp for identity, fp in sorted(present.items()) if fp}
    if not fingerprints and wide:
        stand_in = await stand_in_code(
            repo, project_id=project_id, repo_id=repo_id, branch=branch, roots={"": list(wide)},
        )
        fingerprints = dict(sorted(stand_in.get("", {}).items()))
    return CodeCheck(
        commit=commit,
        fingerprints=fingerprints,
        unresolved_names=tuple(sorted(set(unresolved))),
    )
