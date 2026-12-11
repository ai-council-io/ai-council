"""Identity of a review unit: what it IS, and whether a stored result still applies.

Review is the STATE of a line of development, not a run. A run is a reconciliation
of that state against the current diff, so the cost is proportional to what changed
since the last review rather than to the size of the change. That only works if a
unit can be recognised across runs, which is what this module decides.

Two identities, deliberately separate, because they answer different questions:

``UnitKey``
    what this unit IS — operation plus the CURRENT normalised path, with no
    content in it. Coverage therefore survives an edit: the unit that was
    reviewed yesterday is still the same unit after somebody changes its body.

``Fingerprint``
    whether a SAVED result still applies — the hunks plus every other input that
    could change the answer. A mismatch means re-review; it never means the unit
    is new.

One of them alone is wrong in each direction, and both directions have been paid
for elsewhere in this repository. A content-derived key makes every edit a brand
new unit and empties the reuse bucket forever. A path-only identity makes a
verdict computed under other conditions look fresh.

**This module has no caller yet.** It is a leaf of the reconciliation step, which
is built before the first model run precisely so that calling a model becomes one
outcome for a unit rather than the point of the run. Until that step exists,
nothing here executes in production — said plainly rather than left to be
discovered by someone grepping for a working feature.
"""

from __future__ import annotations

import functools
import hashlib
import posixpath
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Final

from ai_council_shared.agent_job_contract import DEFAULT_REVIEW_LANGUAGE
from ai_council_shared.git_branches.diff_text import ChangedFile

from review_service.domain.anchoring import Hunk

#: The SHAPE of a stored unit result — its buckets, its verdict kind, the fields a
#: reader acts on. Declared, not derived, and it enters the fingerprint.
#:
#: Why a constant rather than part of the prompt hash: this changes WITHOUT the
#: prompt moving. Widen a verdict from two states to three, or start storing the
#: hunk a finding is anchored to, and every saved result is a different thing while
#: the prompt is byte-identical. rag-service already carries this split —
#: ``_POINT_FORMAT`` beside ``EmbeddingModel.identity`` — and its gate patches the
#: constant and requires the hash to move. So does the gate here.
#:
#: Bump this whenever the stored shape changes. The cost of bumping when you did
#: not have to is one re-review; the cost of not bumping is a reader acting on a
#: record whose shape it does not understand.
#:
#: v2 (ADR-160): a finding now keeps the reviewer's title and the code it was placed
#: on. A verdict reused from v1 would keep findings with neither — a screen showing
#: code for some findings of a line and none for the others, for no reason a reader
#: could see.
RESULT_FORMAT: str = "v2-titled-excerpted-verdict"

#: Separator for hashed parts. A byte no input can contain, so two different
#: tuples of parts cannot flatten into one string.
_SEP: Final = "\x1f"


@dataclass(frozen=True)
class UnitKey:
    """What a review unit IS: an operation on a path, with no content.

    The old path of a rename is NOT here, and that is the whole point. Their
    natural diff-item identity takes both sides, which is right for a diff and
    wrong for reuse: one and the same content gets two different keys depending
    on whether it arrived as a rename or as an addition, so a refactor that
    renames a thousand untouched files re-reviews all thousand. The old path
    travels beside the unit as a search attribute — it is how the previous
    result is FOUND, never part of what the unit is.
    """

    operation: str
    path: str

    def token(self) -> str:
        return f"{self.operation}:{self.path}"


@dataclass(frozen=True)
class ReviewUnit:
    """A unit plus the attributes used to FIND its previous result.

    ``previous_path`` is the other side of a rename. It is deliberately here and
    not in :class:`UnitKey`: the key says what the unit is, this says where to
    look for what was said about it last time. Keeping them apart is what makes a
    pure rename land in REUSED instead of CHECKED.
    """

    key: UnitKey
    previous_path: str = ""

    def lookup_paths(self) -> tuple[str, ...]:
        """Paths a stored result for this unit may be filed under, best first."""
        if not self.previous_path or self.previous_path == self.key.path:
            return (self.key.path,)
        return (self.key.path, self.previous_path)


@dataclass(frozen=True)
class DiffFile:
    """One FILE of a diff — the thing the denominator counts.

    Deliberately a file rather than a path string. The branch road hands the
    overlay a FLAT list carrying both sides of every rename, on purpose, so the
    old path's nodes leave and the new path's enter. Counting that list as the
    denominator inflates it by one per rename, and a refactor that renames a
    thousand untouched files would then report half the coverage it achieved.
    """

    operation: str
    path: str
    previous_path: str = ""
    #: What identifies the material this file is judged on — stated by whoever
    #: produced the file, because only they know what they hold.
    #:
    #: Two shapes exist and both are legitimate. The BRANCH road has no hunks at
    #: the moment a unit is fingerprinted (they are fetched later, and only for
    #: the groups that found something), so it states git's own answer: the blob
    #: sha and the mode of the side under review. The SUPPLIED roads have no
    #: repository and no sha, so they state their diff text — see
    #: :func:`supplied_files`, which is the only place that derivation lives.
    #:
    #: EMPTY is not an identity, it is a producer that did not answer. A file
    #: carrying material and no identity is REFUSED a fingerprint rather than
    #: signed with the empty string, which every such file would share — reuse
    #: would then hand one file's verdict to another, silently and forever.
    material_id: str = ""
    #: Whether there is anything here a reviewer could READ.
    #:
    #: A unit that changed but carries nothing readable — a binary blob is the
    #: measured case — is WAIVED rather than sent: the model would answer
    #: `{"findings": []}` about an empty prompt and the unit would be stored as
    #: reviewed-clean. This is the file's own statement rather than a look at the
    #: hunks in hand, because on the branch road there are none in hand and
    #: "nothing here to read" and "not fetched yet" are opposite facts.
    has_material: bool = True


def supplied_files(
    files: Sequence[DiffFile], hunks: Sequence[Hunk],
) -> tuple[DiffFile, ...]:
    """Fill in what a caller who HANDED OVER the whole diff already knows.

    The two supplied roads (`RunReview`, `ReviewSuppliedDiff`) have no repository
    to ask, so both of their answers come from the hunks that arrived with the
    files: a path with readable lines has material, and its text is what
    identifies it.

    One function rather than a rule at each servicer: the two roads are different
    messages and would otherwise carry two spellings of one idea, and a third
    spelling would appear the first time a test needed a filled file.
    """
    lines: dict[str, list[str]] = {}
    for hunk in hunks:
        lines.setdefault(hunk.file_path, []).extend(hunk.lines)
    filled: list[DiffFile] = []
    for file in files:
        text = "\n".join(lines.get(file.path, ()))
        filled.append(replace(
            file,
            # The path is folded in so two files with identical text are two
            # identities: the fingerprint's other half already carries the key,
            # but a caller reading `material_id` alone must not be misled.
            material_id=f"{file.path}\x1f{text}" if text.strip() else "",
            has_material=bool(text.strip()),
        ))
    return tuple(filled)


def measured_files(files: Sequence[ChangedFile]) -> tuple[DiffFile, ...]:
    """State what a change COUNCIL measured is judged on, without reading a line.

    The sibling of :func:`supplied_files`, and they sit together because they are
    two answers to one question. A caller that handed over the whole diff knows
    its text and nothing else; Council, measuring the change itself, has git's own
    content address and has NOT read the file — the hunks are fetched later, and
    only for the groups that raise something.

    So the identity is git's answer verbatim: the blob sha of the side under
    review, and the mode beside it because `chmod +x` moves no bytes and is
    exactly the change an identity built on the sha alone would file as already
    reviewed.

    ``has_material`` travels from the measurement rather than from a look at the
    hunks, for the same reason: on this road there are none in hand, and "nothing
    here to read" and "not fetched yet" are opposite facts only the producer can
    tell apart.
    """
    filled: list[DiffFile] = []
    for file in files:
        if file.blob_sha:
            material_id = f"{file.blob_sha}\x1f{file.mode}"
        elif file.operation == "deleted":
            # A deletion has no sha and no mode BY CONSTRUCTION — the side under
            # review has no file — and it still has material: the removed lines
            # are what a reviewer reads. Signed with what the record does carry,
            # every deletion in a change would render as one identity and hand
            # each other's verdicts back.
            #
            # The path alone is coarser than a blob sha and never wrong here,
            # because the fingerprint already carries the overlay watermark and
            # the watermark IS this diff's two ends. A deletion therefore stales
            # exactly when either end moves, which is the most a run can know
            # about a file that is not there.
            material_id = f"deleted\x1f{file.path}"
        else:
            # The measurement did not answer. Left EMPTY rather than filled with
            # anything plausible: `run_review` refuses to sign an empty identity,
            # so the unit is re-reviewed and says why, instead of sharing one
            # identity with every other unanswered file in the change.
            #
            # NOT REACHABLE on today's branch road, measured rather than assumed.
            # `changed_files` diffs `base..head` — two commits, never a working
            # tree — and git prints the all-zeros destination blob there only for
            # a deletion, which the branch above already caught. Probe, run in a
            # throwaway repo carrying one change of every kind:
            #
            #   git diff --raw --no-abbrev -M HEAD~1..HEAD
            #   -> add, typechange, modify, chmod-only and rename each carry a
            #      real destination sha; only the D record carries 0 * 40
            #
            # So this defends against a PRODUCER that does not exist yet — a
            # working-tree diff (git has no blob for an unstaged edit), an
            # unmerged entry, a measurement that half-answered. Kept because the
            # alternative to an unsignable identity is a plausible one, and this
            # is the branch where a wrong guess is silent forever.
            material_id = ""
        filled.append(DiffFile(
            operation=file.operation,
            path=file.path,
            previous_path=file.previous_path,
            material_id=material_id,
            has_material=file.has_material,
        ))
    return tuple(filled)

def select_units(files: Sequence[DiffFile]) -> tuple[ReviewUnit, ...]:
    """The units a run is accountable for — one per file, in the order given.

    Refuses a duplicate key rather than silently collapsing it. Two files that
    normalise to one path is a defect in whatever produced the diff, and letting
    it through would surface later as "this unit was already recorded", which
    reads as a broken RUN rather than a broken input.
    """
    units: list[ReviewUnit] = []
    seen: set[UnitKey] = set()
    for entry in files:
        key = unit_key(entry.operation, entry.path)
        if key in seen:
            raise ValueError(
                f"the diff names {key.path!r} twice — the denominator counts files, "
                f"and two files cannot be one unit",
            )
        seen.add(key)
        units.append(ReviewUnit(
            key=key, previous_path=normalise_path(entry.previous_path)
            if entry.previous_path.strip() else "",
        ))
    return tuple(units)


@dataclass(frozen=True)
class OverlayWatermark:
    """The graph state the unit's grouping was read from — BOTH commits.

    An overlay is a branch's difference from its base, i.e. a relation between
    two commits, and for a long time only one of them was recorded: a branch
    could stand still for a month while its base moved a hundred commits, and
    every answer about it looked fresh (AF-66, fixed by ``overlay_base_sha``
    travelling beside ``overlay_sha``). Carrying the tip alone here would
    reproduce that defect one level up, in a mechanism whose entire job is to
    decide what is still current.

    The error direction is stated on purpose: this OVER-invalidates. A recompute
    that changed nothing still stales the unit. That is the safe side, and this
    project has chosen it twice before.
    """

    tip_sha: str
    base_sha: str


@dataclass(frozen=True)
class RuleIdentity:
    """One rule as the fingerprint signs it: its address AND its current text.

    **A type rather than a string, and that is the whole point.** The docstring
    below used to say "fqn plus content hash" while the parameter took
    ``tuple[str, ...]``, so a caller assembling rule tokens from a delivery query
    would produce `convention/no-smart-gateway` — an address with no hash — and
    the fingerprint would sign it without complaint. Two versions of one rule
    then hash identically, the stored verdict is reused, and a unit is reported
    covered against a rule that no longer says what it said. Silent, and exactly
    the shape AF-31 measured: 354 verdicts signed with `sha256("")` because a
    listing projection did not ask for `content_hash`.

    That is not hypothetical here. Measured 2026-09-01 on graph-service's
    convention queries: the five that FILTER by `audience` — the delivery ones a
    review rule set must come from — project no `content_hash` at all, and the two
    that project it do not filter. The intersection is EMPTY, so the first caller
    to assemble a rule set has nothing to put in this field and, as a bare string,
    no reason to notice.

    With the hash required, that caller cannot express a rule it could not read.
    It has to refuse, and a refusal names the missing projection instead of
    producing a plausible hash. Reachability shifted, not a check added — the same
    move as `OverlayKey` and as `author_finding`'s composed scope.
    """

    fqn: str
    content_hash: str

    def __post_init__(self) -> None:
        if not self.fqn.strip():
            raise ValueError("a rule identity needs an address")
        if not self.content_hash.strip():
            raise ValueError(
                f"rule {self.fqn} carries no content hash — signing it would make "
                f"two versions of one rule identical, so a verdict computed under "
                f"the old text would be reused under the new one. The delivery "
                f"queries do not project `content_hash`; read it before signing",
            )
        for field_name, value in (("fqn", self.fqn), ("hash", self.content_hash)):
            if _SEP in value:
                raise ValueError(
                    f"a rule {field_name} may not contain {_SEP!r}: it is the "
                    f"separator the fingerprint joins parts with, so a value "
                    f"carrying one could impersonate a different set of inputs",
                )

    def token(self) -> str:
        """What the fingerprint hashes. Both halves, always."""
        return f"{self.fqn}@{self.content_hash}"


@dataclass(frozen=True)
class ReviewerIdentity:
    """Who reviews, and with what words.

    The prompt is folded by VALUE, not by a declared version number, following
    ``EmbeddingModel.identity`` — the prompt IS the text that reaches the model,
    so a number beside it can be bumped, or forgotten, independently of what
    actually changed. AF-221 measured the cost of the second: a cap sat outside
    the identity, changing it moved no hash, and nothing ever looked stale.

    Consequence, and it is a constraint on the product rather than on this
    module: **the review prompt must not be overridable per installation.** A
    locally edited prompt gives two stands different identities for one unit,
    and neither can see that the other disagrees.
    """

    reviewer_class: str
    prompt_text: str
    #: The language the reviewer writes in (ADR-165), carried to the host worker beside
    #: the model. NOT folded separately by `identity`: it is already in `prompt_text`,
    #: which `review_instruction(language=...)` composed — a second fold would be a
    #: second answer to the same question. English is the language the instruction is
    #: written in, and the default of an identity built without one.
    language: str = DEFAULT_REVIEW_LANGUAGE

    def identity(self) -> str:
        return _SEP.join((self.reviewer_class, self.prompt_text))


@dataclass(frozen=True)
class Fingerprint:
    """Resolved (``value`` set) or refused (``unusable_reason`` set). Never both.

    The refusal is the third state, and it exists because the two-state version
    fails in the one direction nobody notices. Hashing an unknown input as an
    empty string makes two DIFFERENT unknowns produce the same digest, and a
    digest that matches reads as "already reviewed" — so a unit nobody could
    identify gets silently skipped, with the report counting it as covered.
    """

    value: str = ""
    unusable_reason: str = ""


def normalise_path(path: str) -> str:
    """Repository-relative POSIX path, so one file has one spelling."""
    return posixpath.normpath(path.strip().replace("\\", "/")).lstrip("/")


def unit_key(operation: str, path: str) -> UnitKey:
    return UnitKey(operation=operation.strip(), path=normalise_path(path) if path.strip() else "")


def fingerprint(
    *,
    key: UnitKey,
    material: str,
    rules: tuple[RuleIdentity, ...] | None,
    reviewer: ReviewerIdentity,
    group_anchor: str | None,
    overlay: OverlayWatermark,
) -> Fingerprint:
    """Whether a saved result for ``key`` still applies.

    ``group_anchor`` is the directory the unit was grouped under, and ``""`` is
    one: `group_units` anchors at ``posixpath.dirname``, which is ``""`` for a file
    at the repository ROOT. An anchor nobody could name is ``None``, and only
    ``None`` refuses. The two shared one spelling until 2026-09-23, so every root
    file was refused, never stored, and judged by the model again on every run —
    measured on git_test, `export_report.py` came back ``reused 0 · checked 1``
    with nothing moved.

    ``material`` identifies WHAT was reviewed, and the caller decides what that
    is — git's blob sha and mode where a repository can be asked, the diff text
    where one was handed over. It was called ``hunks`` and held the text, which
    could not serve a caller that fingerprints BEFORE the hunks are fetched; the
    parameter was renamed rather than repurposed so every call site had to answer
    the question again.

    ``rules`` is the identity of the rules that APPLY to this unit — not the whole
    rulebook. :class:`RuleIdentity` makes both halves mandatory, so a caller that
    could not read a rule's ``content_hash`` cannot sign a fingerprint at all. That is what makes an edit to one review
    rule stale exactly the units it binds to, and an edit to an authoring rule
    stale nothing at all. It is a SET: the order a query happens to return them
    in is not a fact about the unit.

    ``None`` means the rule set could not be READ, and is refused. An empty tuple
    means no rule binds here, which is an ordinary answer and resolves.

    Every input is checked before anything is hashed, because a refusal is only
    useful if it names the input that is missing — a caller that is told "the
    file could not be identified" has to re-review it, and a caller told WHY can
    fix the cause instead.

    **``overlay`` is here for a different reason than the design document gives,
    and the difference decides whether a future change may drop it.** The plan
    justified it with "the group's membership and anchor are read from the graph,
    and the graph of a branch is an overlay". Measured 2026-09-02: ``group_units``
    is ``posixpath.dirname`` over the paths — a pure function needing no graph at
    all, which is exactly the property the directory anchor was chosen for. So
    that justification does not describe this code, and a reader who takes it at
    face value concludes the watermark is vestigial once grouping is graph-free.
    It is not. Two OTHER inputs do come from the branch overlay and move when the
    sweep recomputes it:

        rules      `rules_reader.rules_for` binds per branch — a file that exists
                   only on this line gets its rules only through the overlay
                   (ADR-061), so a recompute can change which rules apply
        reuse      the stored results being matched against live in the overlay

    Neither is visible in this function's arguments as a graph read, which is why
    the wrong reason survived: the watermark is the only input that CARRIES the
    overlay's state, and dropping it would let a recompute change what a rule says
    while every fingerprint stayed identical. That is AF-66 in this subsystem, and
    it is the direction that fails silently.
    """
    missing = _first_unresolved(key, rules, reviewer, group_anchor, overlay)
    if missing:
        return Fingerprint(unusable_reason=missing)

    assert rules is not None  # narrowed by _first_unresolved
    assert group_anchor is not None  # likewise
    parts = (
        RESULT_FORMAT,
        key.token(),
        material,
        # Sorted: a set, not a sequence. Joined with the same separator, which is
        # why a rule identity may not contain it.
        _rules_token(rules),
        reviewer.identity(),
        group_anchor,
        overlay.tip_sha,
        overlay.base_sha,
    )
    return Fingerprint(value=hashlib.sha256(_SEP.join(parts).encode()).hexdigest())


@functools.lru_cache(maxsize=1024)
def _rules_token(rules: tuple[RuleIdentity, ...]) -> str:
    """The rule half of a fingerprint: every identity's token, sorted and joined.

    Cached by value, because a run fingerprints every unit and most units of a project share
    their rulebook: at ten times big-crm that is 2 700 sorts of the same 1 420 tokens. Pure, so
    two equal sets of rules can only ever produce one string.
    """
    return _SEP.join(sorted(rule.token() for rule in rules))


def _first_unresolved(
    key: UnitKey,
    rules: tuple[RuleIdentity, ...] | None,
    reviewer: ReviewerIdentity,
    group_anchor: str | None,
    overlay: OverlayWatermark,
) -> str:
    """The first input that cannot be identified, phrased for a person.

    Ordered from the unit outwards, so the reason names the nearest cause rather
    than whichever check happened to be written first.
    """
    if not key.operation:
        return "the unit's operation is unknown, so it cannot be identified"
    if not key.path:
        return "the unit's path is unknown, so it cannot be identified"
    if rules is None:
        return (
            "the rules applying to this unit could not be read — which is not the "
            "same as no rule applying, and must not be reused as if it were"
        )
    if not reviewer.reviewer_class:
        return "the reviewer class is unknown, so two reviewers would share one result"
    if not reviewer.prompt_text:
        return "the reviewer's prompt text is unknown, so its identity cannot be folded in"
    # `is None`, never falsiness: `""` is the repository root, a real directory.
    if group_anchor is None:
        return (
            "the group anchor is unknown, so a result obtained beside different "
            "neighbours could be reused here"
        )
    if not overlay.tip_sha or not overlay.base_sha:
        return (
            "the overlay watermark is incomplete — an overlay is a relation between "
            "two commits, and half of it identifies nothing"
        )
    return ""
