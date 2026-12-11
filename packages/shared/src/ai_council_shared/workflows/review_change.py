"""What a review is ABOUT, measured where git lives rather than where it is planned.

The contract between review-service, which plans a run, and the orchestrator,
which is the only container holding git and the ``/clones`` volume. review-service
sends the address of a line; the orchestrator sends back the files that differ
between its two ends and the identity of each file's reviewed content.

## What crosses, and what deliberately does not

**Hunks do not.** A change of five hundred files is roughly a megabyte and a half
of diff; the list of paths that describes it is about thirty kilobytes. Both a
Temporal payload and a gRPC message are bounded, so shipping the material back
would put the whole diff on the return leg of a hop it was moved off in order to
avoid. The reviewer reads its own checkout — the worker already stands in one —
and review-service asks for the hunks of the groups that actually found
something, when it knows which those are.

**The ceiling is measured, and it is a DEFAULT nobody here set.** Two of them, on
this stand's Temporal 1.29.7 (`temporal operator cluster system` — the server's
own answer, not the CLI's version):

* ``limit.blobSize.error`` = **2 MiB** exactly. Bracketed by starting workflows
  with a payload either side of it: 2 048 034 B accepted, 2 097 188 B refused
  with ``Blob data size exceeds limit.`` The refusal takes the WHOLE workflow —
  there is no partial start to recover from.
* ``limit.blobSize.warn`` = **512 KiB** exactly. Bracketed the same way against
  the server log: 512 034 B silent, 532 514 B logs ``Blob data size exceeds the
  warning limit.``

Neither is configured anywhere. ``/etc/temporal/config/dynamicconfig/docker.yaml``
is zero bytes in the running container and no compose file, script or env sample
in this repository names ``blobSize`` — so both numbers arrive from the image and
will move, in silence, the next time the pin does. Exactly
``a-runtime-default-is-part-of-the-call-and-invisible-to-enumeration``: a grep of
this repository finds no ceiling at all.

At the ~3 KB per file this design assumes, that is a WARNING from about 171 files
and a REFUSAL from about 683 — arithmetic on the measured thresholds, not a
measurement of file sizes. So the hard limit is the rarer half of the argument.
The warn is logged per ``StartWorkflowExecution``, which means a hunks-carrying
request would print a line with a full workflow id into the Temporal log on EVERY
review over half a megabyte, where it masks the warnings that mean something.

The probes, so this can be refuted rather than believed::

    docker exec ai-council-temporal-1 temporal operator cluster system \\
      --address temporal:7233                       # which version's defaults
    docker exec ai-council-temporal-1 \\
      wc -c /etc/temporal/config/dynamicconfig/docker.yaml   # 0 = nobody set them
    # and the keys that would move them, if anyone ever did:
    #   limit.blobSize.error  /  limit.blobSize.warn

## Why there is no second file dataclass here

The files travel as :class:`~ai_council_shared.git_branches.diff_text.ChangedFile` — the
type the producer already returns — rather than as a review-shaped copy of it. A
copy would be a mapper between the producer and its reader, and a field added to
one side of a mapper nobody remembers is dropped in silence: no error, no
warning, no failing test. The type lives in `git_branches.diff_text`, which runs
no git, so the import brings a dataclass into the workflow and not a capability.

## The emptiness is load-bearing, twice

`ReviewChangeMeasurement.reason` is empty when the measurement HAPPENED — the
convention this package already carries in `BranchReport.unreadable_reason`,
`MaterialClone.unreadable_reason` and `ChangedFiles.unreadable_reason`. An empty
`files` with an empty `reason` is then a real answer: the two ends do not differ,
which is a legitimate run covering zero units. An empty `files` with a reason is
the opposite — nothing was measured — and a caller that could not tell them apart
would report a failed read as a clean review of an empty change.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress


@dataclass
class ReviewChangeInput:
    """WHICH line to measure. The same address a sighted run is equipped from.

    Reused rather than redefined: the two roads name the same thing, and a second
    address dataclass obliged to agree with this one would be decoded by Temporal
    BY FIELD NAME — so the day they diverged the workflow would not raise, it
    would fail to activate and retry its task forever.
    """

    address: ReviewMaterialAddress = field(default_factory=ReviewMaterialAddress)
    #: Measure the branch's OWN change (ADR-169): from where it left ``address.base_sha``'s
    #: line, not from that line's tip. The tip compares two trees, so everything the base
    #: gained after the cut arrives as the branch's change reversed — 270 files for a 24-file
    #: merge request in production, 2026-09-25.
    #:
    #: A flag on the INPUT rather than a change of meaning under the same input, for two
    #: reasons: an execution recorded before this field decodes it as False and replays the
    #: road it ran (ADR-047), and a caller one release behind keeps getting the answer it
    #: knows how to read.
    measure_from_fork: bool = False


@dataclass
class ReviewChangeMeasurement:
    """The files a review would cover, or the reason none could be named.

    ``base_sha`` and ``head_sha`` are echoed rather than left to the caller's
    memory of what it asked for. They are what the file list is TRUE OF, and a
    run that signs its units with ends it re-derived on its own side has two
    answers to one question with nothing holding them together.
    """

    files: list[ChangedFile] = field(default_factory=list)
    base_sha: str = ""
    head_sha: str = ""
    #: EMPTY means measured. See the module docstring: this is what separates
    #: "the two ends do not differ" from "nothing was read".
    reason: str = ""
    #: On the fork road: the tip of the base line the fork was found against — what the
    #: caller SENT as ``base_sha``, echoed because ``base_sha`` now names the fork. EMPTY
    #: means the measurement was not taken from a fork, which is what a caller asking for
    #: one reads as "an orchestrator older than the question answered".
    base_line_sha: str = ""
    #: The commit of the base line that took the branch in, when it is merged there by a merge
    #: commit — the change measured is then the one its merge request carried.
    merged_at: str = ""


@dataclass
class ReviewHunksInput:
    """WHICH files' material to read, at the same address the run was measured.

    The second ask of the branch road, and the reason the first one can be a list
    of paths. review-service plans a run from the file list alone, dispatches the
    groups, and comes back here only for the groups whose replies produced
    findings — so the material that crosses is the material a finding is about to
    be placed on, not the whole change.

    ``files`` carries `ChangedFile` rather than paths because a RENAME has two
    ends and ``-M`` needs both to recognise it; `diff_hunks` builds the pathspec
    out of them so no caller can pass half of one. The list is also what the
    caller already holds — it came back from the first measurement — so there is
    nothing to re-derive and nothing to disagree about.

    An EMPTY list is a real question with the answer "nothing", not a request for
    everything. It happens whenever a run's groups all came back without findings,
    which is the healthy outcome and exactly when fetching the whole diff would be
    most wasteful.
    """

    address: ReviewMaterialAddress = field(default_factory=ReviewMaterialAddress)
    files: list[ChangedFile] = field(default_factory=list)


@dataclass
class ReviewHunksMeasurement:
    """The material of the files that were asked for, or why none was read.

    Same tri-state as its sibling, and load-bearing for the same reason: an empty
    ``hunks`` with an empty ``reason`` is a genuine answer — every file asked
    about was binary, or moved no lines — while an empty one with a reason means
    the read failed. A caller that could not tell them apart would place no
    findings and report that as nothing to place.

    ## Why the ends are NOT echoed here, unlike `ReviewChangeMeasurement`

    Deliberate, and stated because a sibling carries them. The first measurement
    echoes the ends because it may RESOLVE them: review-service can send a base it
    does not know and the workflow works it out, so the file list would otherwise
    be true of a range the caller cannot name. This ask carries no such freedom —
    the caller sends the ends the run was already signed with, and the workflow
    resolves nothing — so an echo could only ever repeat the question back, and a
    field that cannot disagree is a field nobody will check.
    """

    hunks: list[DiffHunk] = field(default_factory=list)
    #: EMPTY means read. See the class docstring: this is what separates "these
    #: files hold nothing showable" from "the material could not be read".
    reason: str = ""
    #: Where in the REQUEST's file list this answer stopped, because it reached
    #: `REVIEW_HUNKS_ANSWER_CAP_BYTES` (ADR-169): the files from this index on were not read, and
    #: the caller asks again with exactly those. ``0`` means the answer is whole — never "nothing
    #: was read": every answer carries, or names as too large, at least its first file, so a
    #: remainder always starts past it. An index rather than the files themselves because the
    #: caller holds the list, and 2 700 paths echoed back would weigh a third of the answer.
    #: An orchestrator older than the field never sets it, and its one answer is then all there
    #: is — the shape every read had before.
    unread_from: int = 0
    #: Files whose material ALONE weighs more than one answer may carry, with that weight in
    #: bytes as Temporal would carry it. Never sent, and never asked for again: a finding on one
    #: stays unplaced, and the reader is told this is why.
    too_large: dict[str, int] = field(default_factory=dict)


#: The heaviest answer one hunks read hands back, weighed as Temporal carries it
#: (`temporal_wire.wire_bytes`). The activity's result and the workflow's result are this one
#: object, and each is refused over 2 MiB (``limit.blobSize.error``) — a whole branch's material
#: went in one answer until ADR-169, and at ten times big-crm that is ~15 MB (1 010 628 bytes of
#: `git diff` measured on its largest run, a quarter of it non-ASCII at three times its UTF-8
#: bytes on the wire). Half the wall, so the frame around the hunks can never be what crosses it.
REVIEW_HUNKS_ANSWER_CAP_BYTES = 1024 * 1024

#: The heaviest file list one measurement of a change hands back, as Temporal carries it. The
#: list is the denominator a review is planned from, so it cannot be paged like hunks: a run
#: judges every file of it or says which it did not. At ten times big-crm's largest run (2 700
#: files) it weighs a few hundred kilobytes; over this, the measurement refuses BY COUNT — "this
#: change has N files, one review carries about M" — rather than meeting the 2 MiB wall.
REVIEW_CHANGE_ANSWER_CAP_BYTES = 1024 * 1024


__all__ = [
    "REVIEW_CHANGE_ANSWER_CAP_BYTES",
    "REVIEW_HUNKS_ANSWER_CAP_BYTES",
    "ReviewChangeInput",
    "ReviewChangeMeasurement",
    "ReviewHunksInput",
    "ReviewHunksMeasurement",
]
