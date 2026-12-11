"""A model's finding, addressed where it will live: the line's own overlay.

Two decisions of step 4a meet here, and neither is expressible anywhere else:

**Source kind `model`.** A finding the model wrote is not an analyzer finding
that happens to share a rule name, and their verdicts are not interchangeable.
The kind is therefore part of the fingerprint rather than a label beside it —
:func:`ai_council_shared.finding_identity.finding_fingerprint` hashes it in, so
two kinds whose evidence reads alike cannot collide.

**Written into the branch overlay, never the base.** Review writes to the line of
development it is reviewing and to nothing else. The scope is COMPOSED here from
project, repository and branch rather than accepted as an argument, so addressing
the base is not a mistake a caller can make — the same discipline
`task_overlay_id` applies after a raw id reached a teardown and made it miss
(`knowledge/note/42b7263c…`).

## What a node must carry to survive

`prune_overlay` sweeps overlay nodes on somebody else's schedule: a node whose file
no longer differs from the base's tip, and a node left with no edges. A judgement
is not derived from a file — it is AUTHORED about the branch — so it carries
`authored_overlay_props()` and BOTH passes leave it alone (ADR-171). Without that
stamp the finding is removed by a mechanism that is right about every other node
it touches: every file of a merged branch matches the base's tip, and the path
pass once took a whole line's review with it (PROJ-10387, 2026-09-27). What leaves
the line's change is retired by the review that measured the change
(`graph_writer.RETIRE_DEPARTED_UNIT_RESULTS`, `RETIRE_SUPERSEDED_FINDINGS`).

## The FQN, and why the unit is not in it

Following the external-findings scheme (`knowledge/decision/2da58a09…`), which
was fixed after its FQN turned out to be the finding's ORDINAL in a batch:

    finding/model/c-<fingerprint>

One segment after `model/`, deliberately: `graph_service/domain/search.py` splits
FQNs on `/` to strip the repository segment, so a key carrying a separator
changes the shape of the FQN for everyone who parses it. A review unit's key is a
FILE PATH and cannot be a segment, so it is not in the address at all — the
fingerprint already signs the rule and the quoted fragment, and the overlay is
per-branch, so nothing outside this line can collide with it.

**Two identical findings collapse into one node, and that is correct here.** The
external scheme numbers repeats within their group because two analyzer findings
on one file are two defects. A model that states the same rule about the same
fragment twice has said one thing twice.

## A finding that cannot be identified is REFUSED, not stored

If the fingerprint is unusable — the model quoted nothing, so there is no content
to sign — this module returns a refusal rather than inventing an address. Storing
it would create a NEW node on every run: the finding would multiply quietly and
each copy would read as a fresh judgement. The refusal is a value the caller
records beside its other dropped findings, not an exception and not a silence.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ai_council_shared.finding_identity import SourceKind, finding_fingerprint
from ai_council_shared.overlays import authored_overlay_props, branch_overlay_id

from review_service.domain.anchoring import Anchor
from review_service.domain.excerpt import encode_excerpt
from review_service.domain.finding import Place
from review_service.domain.reply import RawFinding

#: Property naming who produced the finding. Read by the unified problem feed,
#: which distinguishes review findings from analyzer ones by METADATA rather than
#: by a separate surface.
SOURCE_KIND = "source_kind"

#: What a model finding's FQN carries between its line's scope and its key. Every
#: review read finds a line's findings by this prefix (`review_service.line_findings`),
#: so the writer and the readers spell it once, here.
MODEL_FINDING_SEGMENT = "::finding/model/"

#: The units a finding speaks FOR, newline-joined: the file it is placed in, or
#: every unit of the call that raised it when it is placed nowhere. The FQN carries
#: no unit (see the module docstring), so this is the only record of which verdict
#: a finding belongs to — and what lets a NEW verdict on those units retire it.
REVIEW_UNITS = "review_units"

#: Written only when the run holds a value. `BatchUpsert` MERGES (`SET n += …`), so
#: a finding re-authored without one of these would keep the value an earlier run
#: wrote — a suggestion the model withdrew, a line the finding no longer sits on.
#: The composer therefore NAMES what it left out (`AuthoredFinding.absent`) and
#: graph-service removes each. Pinned by deriving the set from `author_finding`'s
#: own output in `test_a_new_verdict_retires_the_findings_of_the_old_one.py`.
FINDING_CONDITIONAL_PROPERTIES = (
    "suggestion", "reasoning", "unplaceable", "file_path", "line", "title", "excerpt",
)


@dataclass(frozen=True)
class AuthoredFinding:
    """One finding as the overlay will hold it.

    ``absent`` names the optional properties this composition did NOT write, so the
    store removes whatever an earlier run left under them.
    """

    fqn: str
    properties: dict[str, str]
    places: tuple[Place, ...] = ()
    absent: tuple[str, ...] = ()


@dataclass(frozen=True)
class Authoring:
    """A composed finding, or the reason it could not be addressed.

    Exactly one of the two is set, and the constructors below are the only way to
    build it — the fourth combination (a finding AND a refusal) says two
    contradictory things, and whichever a reader trusts the other is a lie.
    """

    finding: AuthoredFinding | None = None
    refused_reason: str = ""
    _built_here: bool = field(default=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self._built_here:
            raise TypeError(
                "an authoring comes from authored() or refused() — assembling one "
                "directly is how an unaddressable finding starts looking stored",
            )


def authored(finding: AuthoredFinding) -> Authoring:
    return Authoring(finding=finding, _built_here=True)


def refused(reason: str) -> Authoring:
    """Refuse, with the cause the caller will record.

    An empty reason is refused in turn: it would render as "nothing to report"
    beside a finding that was dropped.
    """
    if not reason.strip():
        raise ValueError(
            "a refusal to author a finding needs a reason — without one the "
            "finding is dropped and nothing says why",
        )
    return Authoring(refused_reason=reason, _built_here=True)


def violated_rule_props(raw: RawFinding) -> dict[str, str]:
    """The project rule a finding breaks, as node properties — both empty when it names none.

    ``raw`` arrives resolved against the call's rules (`call_scope.CallScope.resolve`), so a name
    is stored only beside the address of a rule that call was given (defect b23c7fb8).
    """
    return {
        "violates_fqn": raw.violates_fqn,
        "violates_name": raw.rule_named if raw.violates_fqn else "",
    }


def author_finding(
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    rule: str,
    raw: RawFinding,
    anchor: Anchor,
    speaks_for: tuple[str, ...],
) -> Authoring:
    """Compose ``raw`` into the node the branch's overlay will hold.

    ``anchor`` decides the places, not the address: an unplaceable finding is
    stored WITH its cause rather than dropped (block B4's third state), so the
    reader can tell "the model was probably wrong" from "the model was probably
    right and there is no line on the new side to attach it to".

    ``speaks_for`` is the unit paths of the call that raised the finding. A
    finding placed in one of them is about THAT unit; one placed nowhere is about
    the call as a whole, and belongs to all of them — so a new verdict on one unit
    of the call cannot retire it alone, because that verdict was reached without
    the rest of what the finding is about. Keyword-only and without a default: a
    caller that does not know which units a finding came from would stamp a
    relation it made up.
    """
    scope = branch_overlay_id(project_id, repo_id, branch)

    fingerprint = finding_fingerprint(
        kind=SourceKind.MODEL, rule=rule, fragment=raw.fragment,
    )
    if fingerprint.unusable_reason:
        return refused(
            f"this finding cannot be addressed, so storing it would create a new "
            f"node on every run: {fingerprint.unusable_reason}",
        )

    if not speaks_for:
        raise ValueError(
            "a finding speaks for at least one unit — the call that raised it had "
            "members, and a finding stamped with none could never be retired",
        )
    placed_in = anchor.place.file_path if anchor.place is not None else ""
    owners = (placed_in,) if placed_in in speaks_for else tuple(sorted(speaks_for))

    properties = {
        "rule": rule,
        "judgement": raw.comment, "category": raw.category,
        **violated_rule_props(raw),
        "severity": str(raw.severity),
        "fingerprint": fingerprint.value,
        SOURCE_KIND: SourceKind.MODEL.value,
        REVIEW_UNITS: "\n".join(owners),
        # Without this the orphan sweep takes the finding: it describes no file,
        # which is exactly the signature of a stub the sweep exists to remove.
        **authored_overlay_props(),
    }
    if raw.suggestion.strip():
        properties["suggestion"] = raw.suggestion
    if raw.reasoning.strip():
        properties["reasoning"] = raw.reasoning
    if raw.title.strip():
        # The reviewer's name for the problem (ADR-160). Written only when there is
        # one, so a re-review that came back without a title does not keep the name
        # an earlier run gave the same finding.
        properties["title"] = raw.title
    if anchor.unplaceable is not None:
        properties["unplaceable"] = anchor.unplaceable.name
    if anchor.place is not None:
        # The place stamped where every other `:Finding` carries it. Not a new
        # convention: 32 516 findings in this graph already keep their place in
        # `file_path`, and it is what the unified problem feed reads
        # (`graph_service/domain/quality.py`). Leaving it off would keep the
        # finding out of the feed — invisible rather than durable.
        #
        # `prune_overlay`'s by-path pass matches on this same property
        # (`coalesce(n.file_path, n.path, '')`), which is why the authored mark
        # must exempt the finding from it: the place is a property of the
        # judgement, not a node of its own, so a pass that took "the place" took
        # the judgement whole — every placed finding of a merged line (ADR-171).
        # A finding whose file left the line's change is retired by the review
        # that measured the change, never by the graph's measure of it.
        properties["file_path"] = anchor.place.file_path
        if anchor.place.line is not None:
            # A STRING, and it cannot be anything else: these nodes reach the
            # graph through `BatchUpsert`, whose wire type is
            # `map<string, string>` (`proto/ai_council/graph/v1/graph.proto`).
            # So this column is mixed across producers — int from the analyzer
            # ETL, str from here. Nothing sorts or computes on it today (the feed
            # returns it and the UI renders `file:line`), and a reader who starts
            # comparing it needs to know before, not after.
            properties["line"] = str(anchor.place.line)
        if anchor.excerpt is not None:
            # The code the finding was placed on, ENCODED because a node property
            # cannot hold a list of lines — codec and format in `domain.excerpt`.
            # Inside the place's branch: an excerpt without a place has nothing to
            # be the code OF.
            properties["excerpt"] = encode_excerpt(anchor.excerpt)

    places = (anchor.place,) if anchor.place is not None else ()
    return authored(AuthoredFinding(
        fqn=f"{scope}{MODEL_FINDING_SEGMENT}c-{fingerprint.value}",
        properties=properties,
        places=places,
        absent=tuple(
            name for name in FINDING_CONDITIONAL_PROPERTIES if name not in properties
        ),
    ))
