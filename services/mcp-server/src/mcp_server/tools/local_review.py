"""Accepting review material measured on somebody else's machine (source I5).

## REACHABILITY: REGISTERED 2026-09-02 — and the five expiries below are HISTORY

Measured after registration, with the roster read in a SUBPROCESS under
`AI_COUNCIL_MCP_TOOL_PROFILE=all`. In-process is not a read: importing `server`
applies the active profile and deletes what it excludes, which is how a sibling gate
came to walk 51 tools of 57 while looking healthy.

    registered tools                 58
    review_local_changes registered  True
    has a fingerprint extractor      True
    accepts a `branch` argument      False   <- the gate's subject, and it is clear
    parameters                       base_sha, model, numstat, patch, project,
                                     remote, repo_id, session_id
                                     (2026-09-17: session_id removed — the caller
                                     is read from the request, mcp_server.caller;
                                     2026-09-22: repo_id -> repo, a name or an id,
                                     and repo/remote optional — see below;
                                     2026-09-24: model removed — the reviewer is
                                     the project's setting, ADR-165)

**Five reasons for this tool being unwired expired in three days, and every one of
them read as current state to somebody after it stopped being true — twice to its own
author.** They are listed rather than deleted, because deleting them keeps the
conclusion and destroys the evidence that the conclusion moved:

    1  review-service has no server, no Dockerfile, no compose entry   expired 09-02
    2  the service serves only GetReviewState — nothing runs a review  expired 09-02
    3  `ensure_material` has ZERO callers                              expired 09-02
    4  mcp-server has no ReviewServiceStub                             NEVER TRUE —
       this module talks to the GATEWAY over HTTP and needs no gRPC stub at all
    5  the signature asks the caller for facts it cannot hold          expired 09-02

Reason 4 is the one worth pausing on: it was not stale, it was **wrong when written**,
and it sat in the list looking exactly like the four that aged. A reason that was never
true and a reason that expired are indistinguishable in prose, and only re-measuring
separates them.

Reason 5 was the last, and its shape is the general lesson. Four parameters asked the
agent for what it cannot know — the branch (its environment measures it) and the line's
incarnation and overlay watermark (they live with the producer). `RunReview` now reads
all three off the `:Branch` node itself, the three field numbers are `reserved` on the
request, and this tool measures its branch rather than accepting one.

> **A reachability paragraph is a measurement with a date, and it reads exactly like a
> fact.** Measure on arrival. Never cite this section as current state.

## What is wired, and the one thing that is not

    @mcp.tool()                          yes
    fingerprint extractor                yes — telemetry/fingerprints.py
    profile entry                        yes — mcp_tool_profiles.yml, [Write]
    import in server.py                  yes

    the collector as a hook              NOT DONE, and it does not block a call.
                                         It would have to be INJECTED — the agent
                                         waits for the review — so it needs a timeout
                                         in its registration and a bound on every network
                                         call it makes. The collector itself is the
                                         hook program's `local-review-material`, and
                                         the schema of `patch` tells the agent to run it.

## First live calls, 2026-09-22 — and what each one broke on

The sentence that stood here ("the tool has never run against a live stack") expired
that morning. Four live calls, each stopped by a different wall:

    08:47  dwh/northwind/airflow   "no working tree reported a branch" — the checkout WAS
                                measured, under the folder project its session ran in
    08:47  northwind-dwh           `repo_id` demanded a UUID the agent never sees; the base
                                check fetched the agent's own remote anonymously and
                                answered "could not read Username … this is our side"
    22:59  ai_council           repository chosen, base resolved in 4.7 s, run dispatched
                                — and every unit refused by the orchestrator's prologue
                                (the line `stable` has no overlay, and the reviewer was
                                addressed by the line's watermark); rendered as
                                "Reviewed 1 unit(s) … Nothing was raised"
    after the fixes             see the review tracker in the knowledge base, the 2026-09-22
                                section (index `knowledge/note/087fdfbe49804b07ac45a2a1721c2350`)

The repairs, each with its own gate: the repository is SELECTED (`_select_repository`),
the base check addresses the repository Council records (ADR-129), the reviewer of a
supplied diff stands at the diff's own base (`RunReviewRequest.base_sha`), and a run
that judged nothing never reads as clean (`_nothing_raised`).


A developer's pre-commit review is the one source where Council never saw the tree the
delta was measured on. The review design's block B1, decision 1, row I5 (knowledge base,
`knowledge/decision/dc54b694d6ab49f395b2d4c40fcff5f1`) states the consequence plainly:
Council cannot recount the path list, so completeness of that list is a property
of the HOOK, not of our measurement. What Council CAN do is check that what arrived
arrived whole, and refuse when it did not.

That asymmetry is why this module exists and why it raises rather than returns a partial
result. The error is one-directional: a truncated delta accepted as complete produces a
verdict of "clean" about code nobody looked at, and there is no later stage that can
notice. A refusal costs a round trip; a false clean costs the review's meaning.

## Integrity, not provenance — and the difference is the honest limit

The check compares the patch against the `numstat` the hook sent WITH it. Both come from
the same machine, so agreement proves the two halves travelled together intact. It does
NOT prove either half describes the tree it claims: a patch taken from a deliberately
narrowed set of files arrives whole and agrees with its own numstat. Provenance is
unverifiable here by construction, is stated in the design as such, and must not be
implied by this module's success.

## Why three refusals and not one

Each has a different OWNER and a different next action, so a caller that cannot tell them
apart sends the reader to the wrong person:

    MATERIAL_TRUNCATED    the hook or the transport lost content   -> re-send
    BASE_NOT_RESOLVED     the named sha is not in our clone        -> fetch deeper / wrong sha
    INSUFFICIENT_GRANTS   the owner's grants fall short            -> an admin grants access

They are an enum rather than three sentences because a caller must be able to branch on
the cause, and a reader counting refusals must not merge two owners into one bucket.

**None of them may be represented as a review that found nothing.** That is the whole
point: the design records a measured case where a mentor's refusal was rendered as
"watched this turn — no concerns", and a refused group recorded as clean makes 100%
coverage reachable by refusing on everything. Hence `raise`, never an empty result.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from ai_council_proto.ai_council.review.v1 import ReviewRunState
from ai_council_shared.agent_budgets import review_poll_ceiling_seconds
from ai_council_shared.git_branches.diff_text import ChangedFile, parse_hunks, parse_patch_files
from ai_council_shared.review_findings import severity_name

if TYPE_CHECKING:  # pragma: no cover - import only for typing
    from ai_council_proto.ai_council.review.v1 import GetReviewStateResponse


class Refusal(Enum):
    """Why material was not accepted. One value per owner, never per sentence."""

    #: The patch and the numstat that travelled with it disagree about what changed.
    MATERIAL_TRUNCATED = "material_truncated"
    #: The base the hook named cannot be resolved in Council's own clone.
    BASE_NOT_RESOLVED = "base_not_resolved"
    #: Reading the context this review needs is not covered by the owner's grants.
    INSUFFICIENT_GRANTS = "insufficient_grants"


class LocalReviewRefusedError(Exception):
    """Material was not accepted, with the cause a reader can act on.

    Raised rather than returned so that no call site can accidentally treat a refusal as
    an empty-but-successful review. `detail` names the specific thing that failed — a bare
    "truncated" sends nobody anywhere.
    """

    def __init__(self, refusal: Refusal, detail: str) -> None:
        super().__init__(f"{refusal.value}: {detail}")
        self.refusal = refusal
        self.detail = detail


@dataclass(frozen=True)
class AcceptedMaterial:
    """What the hook sent, once it has been checked against itself.

    ``files`` are the PATCH's own reading, not the census's. The two have just
    been reconciled by `accept_material`, and only the patch says what happened to
    each file: git's line-oriented census compresses a rename into one display
    field it cannot be recovered from, and the census has no operation at all.
    """

    files: tuple[ChangedFile, ...]
    added: int
    removed: int


@dataclass(frozen=True)
class NumstatCensus:
    """git's compact census of a change, split by what its path field can be read as.

    ``named`` maps a path to its (added, removed) counts. ``moved`` holds the counts
    of the entries whose path field git COMPRESSED into a rename display, and it is
    a list of counts rather than of paths on purpose — see `_numstat_census`.
    """

    named: dict[str, tuple[int, int]]
    moved: tuple[tuple[int, int], ...] = ()

    def line_totals(self) -> tuple[int, int]:
        counts = (*self.named.values(), *self.moved)
        return sum(a for a, _ in counts), sum(r for _, r in counts)


def _numstat_census(numstat: str) -> NumstatCensus:
    """Parse `git diff --numstat` into a census `accept_material` can compare.

    A binary file is reported by git as `-\t-\tpath`; it carries no line counts and is
    recorded as zeroes rather than skipped, because dropping it would make a patch that
    legitimately contains it look like a disagreement.

    **A rename is counted, never parsed, and that is a decision.** The LINE-ORIENTED
    numstat compresses a rename into one display field — `old => new`, or the brace
    form `pkg/sub/{alpha.py => omega.py}` when the two paths share a prefix and/or a
    suffix. Reversing that is guessing: a path may legally contain `{`, `}` and
    `" => "`, and this module's neighbours already refuse to guess at a record they
    cannot express (`git_branches._parse_raw`). So such an entry contributes its line
    counts and its EXISTENCE, and `accept_material` matches the existences against the
    renames the patch itself carries — where `rename from` / `rename to` name one path
    each, unambiguously.

    Measured 2026-09-08 with a control: comparing the display field as a path made
    every `git mv` in a working tree refuse the whole review as MATERIAL_TRUNCATED,
    while the same corpus with the renames excluded was accepted.

    The `--no-index` half of the collector emits `/dev/null => <path>` for an
    untracked file and the collector (`council-hooks local-review-material`) already
    rewrites it to the plain path it enumerated, so a `" => "` reaching here can only be a rename.
    """
    named: dict[str, tuple[int, int]] = {}
    moved: list[tuple[int, int]] = []
    for raw in numstat.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added, removed, path = parts[0], parts[1], parts[-1]
        counts = (
            0 if added == "-" else int(added),
            0 if removed == "-" else int(removed),
        )
        if " => " in path:
            moved.append(counts)
        else:
            named[path] = counts
    return NumstatCensus(named=named, moved=tuple(moved))


def _patch_files(patch: str) -> set[str]:
    """Every path the patch carries, BOTH ends of a rename included.

    A projection of `git_branches.parse_patch_files`, not a second reading of the
    same bytes. It used to be one, and the two disagreed exactly where it cost
    most: this one knew about `--- a/` and the hunk reader did not, so a deleted
    file's lines were attached to its neighbour in the material sent to the model.
    One idea, one implementation.

    Both ends, because the caller is checking a census against a body and a rename
    is declared by git under both names in different places. What a REVIEW UNIT is
    — one file that moved — is the other question, and `AcceptedMaterial.files`
    answers it.
    """
    return {
        end
        for f in parse_patch_files(patch)
        for end in (f.path, f.previous_path)
        if end
    }


def accept_material(
    *,
    patch: str,
    numstat: str,
    base_sha: str,
    resolvable_shas: frozenset[str],
    granted: bool,
) -> AcceptedMaterial:
    """Check carried material against itself, or refuse with a named cause.

    Keyword-only throughout: every argument here is a bare `str`/`bool`, and a positional
    call that transposed two of them would type-check and mean something else.

    The order of checks is deliberate. Grants first, because a review that cannot read its
    context should not spend a round trip parsing a patch it will not use. The base next,
    because an unresolvable base makes the delta unnameable regardless of its integrity.
    Integrity last, as the only check that reads the material itself.
    """
    if not granted:
        raise LocalReviewRefusedError(
            Refusal.INSUFFICIENT_GRANTS,
            "the project owner's grants do not cover the context this review reads; "
            "an administrator must grant access — re-sending the diff will not help",
        )

    if base_sha not in resolvable_shas:
        raise LocalReviewRefusedError(
            Refusal.BASE_NOT_RESOLVED,
            f"base {base_sha} is not reachable in Council's review clone "
            f"(resolved {len(resolvable_shas)} candidate sha(s)); "
            "deepen the clone or check the sha the hook reported",
        )

    census = _numstat_census(numstat)
    files = parse_patch_files(patch)
    missing = sorted(set(census.named) - _patch_files(patch))
    if missing:
        raise LocalReviewRefusedError(
            Refusal.MATERIAL_TRUNCATED,
            "the numstat declares files the patch does not carry: "
            + ", ".join(missing)
            + " — the delta arrived incomplete, so any verdict would cover less than it claims",
        )

    # Renames are matched by COUNT, because the census names them in a display form
    # no reader may reverse — see `_numstat_census`. Counting still catches the
    # truncation this check exists for: a section the body lost takes its rename
    # with it, and the two numbers stop agreeing.
    carried_renames = sum(1 for f in files if f.previous_path)
    if carried_renames != len(census.moved):
        raise LocalReviewRefusedError(
            Refusal.MATERIAL_TRUNCATED,
            f"the numstat declares {len(census.moved)} renamed file(s) and the patch "
            f"carries {carried_renames} — the delta arrived incomplete, so any "
            "verdict would cover less than it claims",
        )

    added, removed = census.line_totals()
    return AcceptedMaterial(
        files=tuple(sorted(files, key=lambda f: f.path)),
        added=added,
        removed=removed,
    )


# --------------------------------------------------------------------------- #
# Rendering the read side.                                                     #
# --------------------------------------------------------------------------- #
#
# `GetReviewStateResponse` carries three states in field PRESENCE, not in a flag:
#
#     reviewed        coverage PRESENT, reason empty       "reviewed, nothing raised"
#     never reviewed  coverage ABSENT,  reason empty       "no review has run here"
#     unavailable     coverage ABSENT,  reason NON-empty   "could not find out"
#
# All three carry an EMPTY findings list, which is why a renderer keyed on
# `len(findings) == 0` reports the strongest claim the service makes — "reviewed and
# nothing was raised" — for a line nobody has ever looked at, and for a read that failed.
# Presence is the discriminator; the findings list is not.


def _render_rate(rate: float | None, selected: int, unmeasurable: str = "") -> str:
    """A coverage rate, or an em dash saying WHICH absence this is.

    `Coverage.rate` is `optional double` precisely so absent and zero stay different.
    Printing `0%` for absent would read as "measured, and it was zero" — the healthiest
    cell on the page for the one run nothing is known about.

    Two absences reach here and they say opposite things. An empty selection means
    there was nothing to review; a supplied file list means the denominator is not a
    denominator at all. Rendering the second as "not measurable over 5 selected"
    would name 5 as the denominator, which is exactly the number that is not one.
    """
    if unmeasurable:
        return f"— NOT MEASURABLE: {unmeasurable}"
    if rate is None:
        return f"— (not measurable over {selected} selected)"
    return f"{rate * 100:.0f}%"


#: What the model says ABOUT a judgement. Read off ONE list rather than named at
#: each render site: three sites printed `rule` + `judgement` and dropped these
#: four, and a seventh field added later would have to find all three again.
#:
#: `title` joins them (ADR-160); the finding's `excerpt` deliberately does NOT. The
#: reader here is an agent reviewing its OWN change, which holds the code and quotes
#: it at will — repeating the lines around every finding would spend its context on
#: text it already has, where a person on the review page has no other copy.
_FINDING_DETAIL_FIELDS = ("title", "severity", "category", "suggestion", "reasoning")


def _finding_fields(finding: object) -> dict[str, str]:
    """The finding's fields as strings, from either shape it arrives in.

    Two shapes reach this module and neither is avoidable: the proto message on
    the state-read path, and the REST result dict on the two run paths. The
    difference is real - `severity` is a proto ENUM on the first and already a
    string on the second - so it is resolved HERE, once, instead of at each
    render site where it would be resolved differently.

    An unset `severity` yields ``""``: ungraded is not `info`, and
    `severity_name` is the one place that decision lives (the api-gateway
    renders the same field for a person through it).
    """
    def read(name: str) -> object:
        if isinstance(finding, dict):
            return finding.get(name, "")
        return getattr(finding, name, "")

    out: dict[str, str] = {
        "rule": str(read("rule") or ""),
        "judgement": str(read("judgement") or ""),
    }
    for name in _FINDING_DETAIL_FIELDS:
        value = read(name)
        if name == "severity" and not isinstance(value, str):
            out[name] = severity_name(value)
        else:
            out[name] = str(value or "")
    return out


def _render_finding(finding: object, *, where: str = "") -> list[str]:
    """One finding, for an AGENT reading a review of its own change.

    Detail lines are omitted when empty rather than printed blank: a review with
    many findings is read by scrolling, and `suggested:` with nothing after it is
    a line that costs attention and carries none. An ungraded finding therefore
    shows no grade at all, which is what the tri-state means.
    """
    f = _finding_fields(finding)
    rule = f"[{f['rule']}] " if f["rule"] else ""
    place = f"  ({where})" if where else ""
    # The reviewer's name for the problem leads when there is one, and the
    # judgement follows it; a finding stored before titles existed reads as before.
    if f["title"]:
        lines = [f"    {rule}{f['title']}{place}", f"      {f['judgement']}"]
    else:
        lines = [f"    {rule}{f['judgement']}{place}"]

    grade = " - ".join(x for x in (f["severity"], f["category"]) if x)
    if grade:
        lines.append(f"      {grade}")
    if f["suggestion"]:
        lines.append(f"      suggested: {f['suggestion']}")
    if f["reasoning"]:
        lines.append(f"      why: {f['reasoning']}")
    return lines


def render_review_state(response: GetReviewStateResponse) -> str:
    """Turn a review-state answer into text a reader can act on.

    The order of these branches is the contract, not a preference. `unavailable_reason`
    is checked FIRST: a failed read carries no coverage, so testing coverage first would
    route it into "no review has run here" and silently convert an error into a fact
    about the line.
    """
    if response.unavailable_reason:
        return (
            "Review state COULD NOT BE READ for this line.\n"
            f"  cause: {response.unavailable_reason}\n"
            "  This says nothing about whether the line is clean — it says the answer "
            "is unknown. Do not read the absence of findings below as a result."
        )

    if response.coverage is None:
        return (
            "NO REVIEW has run on this line.\n"
            "  Nobody has looked, so there is nothing to report and nothing to trust. "
            "This is not a clean bill: an unreviewed line and a reviewed one with no "
            "findings are the same empty list, and only this sentence tells them apart."
        )

    coverage = response.coverage
    header = (
        "Reviewed.\n"
        f"  selected: {coverage.selected}\n"
        f"  coverage: {_render_rate(coverage.rate, coverage.selected, coverage.unmeasurable_reason)}"
    )
    unmatched = _render_unmatched_marks(response)
    if not response.findings:
        return "\n".join([header, "  Reviewed, and nothing raised.", *unmatched])

    lines = [header, f"  {len(response.findings)} finding(s):"]
    for finding in response.findings:
        lines.extend(_render_finding(finding))
        # A person set this finding aside on this change (ADR-162). It is still
        # listed — the review raised it — and the agent must not "fix" it.
        mark = getattr(finding, "dismissal", None)
        if mark is not None:
            who = mark.dismissed_by_name or mark.dismissed_by or "someone"
            lines.append(
                f"      marked not an issue by {who} — it does not count against merging",
            )
    return "\n".join([*lines, *unmatched])


def _render_unmatched_marks(response: GetReviewStateResponse) -> list[str]:
    """Marks whose finding this review does not raise (ADR-162), named by the title
    they kept — the reviewer stopped raising it, or raised it again in other words."""
    marks = list(getattr(response, "unmatched_dismissals", []) or [])
    if not marks:
        return []
    lines = [f"  {len(marks)} earlier 'not an issue' mark(s) not raised by this review:"]
    for mark in marks:
        lines.append(f"    {mark.title or mark.category or mark.fingerprint}")
    lines.append(
        "  If the review raised one of them again in other words, it is listed above "
        "as a new, unmarked finding.",
    )
    return lines


# --------------------------------------------------------------------------- #
# The surface, WRITTEN AND NOT REGISTERED — and the gate that stopped it.       #
# --------------------------------------------------------------------------- #
#
# **STALE HEADING, CORRECTED 2026-09-02 — read the closing note below before this
# paragraph.** `review_local_changes` now DOES carry `@mcp.tool()` (see its
# definition at the foot of this file), and the section title above is wrong. It
# is corrected here rather than rewritten away, because the argument underneath
# is what explains the tool's short signature and is still worth reading.
#
# As written, at the time: `review_local_changes` below is complete and carries no
# `@mcp.tool()`. That was a THIRD blocker, found by the PII gate refusing the
# registration, and it was a design error rather than a wiring gap:
#
#     test_no_registered_tool_accepts_a_branch_argument   ->  FAILED
#
# The gate's reason is exact and applies here word for word: *a branch STATED
# rather than measured was wrong nine times in ten. The tree is the only source.*
# mcp-server has no git repository, so the branch must arrive MEASURED — the
# mechanism is `branch_anchors.measured_branch`, and no tool may take the name.
#
# Reading that made the rest of the signature look wrong too, and it was. THREE
# more parameters asked the caller for things it cannot know:
#
#     incarnation        which incarnation of the line — a graph fact
#     overlay_tip_sha    the watermark the run signs its units with — a graph fact
#     overlay_base_sha   the same, from the base side
#
# An agent cannot answer any of them, so a signature that asks produces either a
# refusal on every call or a confident wrong value — and the second is worse,
# because the watermark enters the unit fingerprint and a wrong one silently
# reuses verdicts taken under a graph state nobody can name.
#
# **THAT HALF IS CLOSED, 2026-09-02, and this paragraph is kept as history rather
# than deleted** — a reader arriving at the tool needs to know why the signature
# is short, not to rediscover the argument. review-service reads all three itself
# (`graph_reader.read_line_identity`, called by `run_review` before it builds the
# runner) and refuses a line the graph does not know. The three field numbers are
# `reserved` on `RunReviewRequest`, by name as well as by number, so the old shape
# cannot come back as a wire-compatible lie.
#
# **AND THAT LAST BLOCKER IS GONE TOO — measured 2026-09-02.** The sentence that
# stood here ("exactly one blocker remains, and it is the branch; registration
# still fails the PII gate") is no longer true and had outlived the code by an
# unknown margin: the signature takes no branch, the name arrives measured through
# `branch_anchors.review_branch`, and the tool is registered, in the profiles and
# in the fingerprint registry. This file's own opening warns that a reachability
# paragraph reads exactly like a fact and must be measured on arrival — that
# warning was earned here, twice, by this very section.
#
# What is STILL not done is the collector's registration as a hook, and that one
# is a declared open choice rather than a gap: the collector
# (`council-hooks local-review-material`) is a service subcommand the agent runs,
# and whoever registers it as a hook owns the trigger decision. The
# collector itself is complete — it carries staged, unstaged AND untracked work
# (the untracked half was added 2026-09-02, after 159 of 159 new files were
# measured missing from the material).
#
# What IS correct and stays: the two gateway client methods, the refusal
# taxonomy, the hunk splitter and the renderer.

from collections.abc import Mapping  # noqa: E402
from typing import Any, Protocol  # noqa: E402

from ai_council_shared.git_remote import same_remote  # noqa: E402

from mcp_server.client import (  # noqa: E402
    get_client,
    repositories_named,
    repository_listing,
    resolve_project,
)
from mcp_server.run_collect import collect_run  # noqa: E402
from mcp_server.server import mcp  # noqa: E402
from mcp_server.tools.branch_anchors import review_branch  # noqa: E402
from mcp_server.tools.review_defects import RegisterCheck, check_findings  # noqa: E402


def _select_repository(
    repositories: Sequence[Mapping[str, Any]], *, repo: str, remote: str,
) -> tuple[str, str]:
    """``(repo_id, "")`` for the repository this change belongs to, or ``("", why not)``.

    Selected from what the caller HOLDS, never demanded as an id it cannot know. Measured
    2026-09-22 08:47 UTC, the first two live calls: the tool took `repo_id`, a
    Council-internal UUID no agent is ever shown, and the agent passed the repository's
    NAME — which reached the orchestrator as an id nobody had.

        repo named (id or name)    that one, or why not
        one repository             that one — naming it adds nothing
        the caller's remote        the forge repository it spells, in any form git prints
        otherwise                  why not, before anything is spent

    ## What it does NOT do

    It never matches a LOCAL repository by remote. A local repository's address is a
    path on Council's disk, and nothing a developer's checkout prints can name it
    (`ai_council_shared.git_remote`) — a local project is reached by being the only
    repository or by its name. And it never picks the first of several candidates: two
    repositories answering one name or one remote is the caller's ambiguity, and a
    guess would review the change against a base it was not written on.
    """
    if not repositories:
        return "", "this project has no repositories"
    if repo:
        named = repositories_named(repositories, repo)
        if len(named) == 1:
            return str(named[0]["id"]), ""
        if named:
            return "", f"{repo!r} names more than one of them"
        return "", f"repository {repo!r} was not found in this project"
    if len(repositories) == 1:
        return str(repositories[0]["id"]), ""
    if remote:
        spelled = [
            r for r in repositories
            if same_remote(remote, str(r.get("canonical_url") or ""))
        ]
        if len(spelled) == 1:
            return str(spelled[0]["id"]), ""
        if spelled:
            return "", f"your checkout's remote {remote} matches more than one of them"
        return "", f"your checkout's remote {remote} matches none of them"
    return "", (
        f"the project has {len(repositories)} repositories, none of them was named, "
        f"and no remote was sent to match against"
    )


def _indented(text: str, prefix: str = "    ") -> str:
    """A multi-line cause, indented under its label so it reads as one block."""
    return "\n".join(f"{prefix}{line}" for line in text.splitlines())


def _wire_files(files: Sequence[ChangedFile]) -> list[dict[str, Any]]:
    """The reviewed files, projected into the wire's dict shape.

    `previous_path` travels because the far end asks a question it is the only
    answer to: `review_service.domain.run._absent_from_the_base` counts a unit the
    base graph cannot hold, and a renamed file is exactly that under its new name.
    Sent as `"modified"` with no previous path — which is what this road did until
    2026-09-08 — that predicate cannot return True on ANY input, and the counter it
    feeds (`entity_rules_could_not_bind`) reads 0 on the one road where every file
    may be new.
    """
    return [
        {"operation": f.operation, "path": f.path, "previous_path": f.previous_path}
        for f in files
    ]


def _hunks_from_patch(patch: str) -> list[dict[str, Any]]:
    """The shared unified-diff reader, projected into the wire's dict shape.

    BOTH halves cross: the raw lines with their leading `+`/`-`/space, and the
    NEW-side start. Neither is derivable from the other — a quote is matched
    against the new side to place a finding, and against the removed side to tell
    "probably right, nowhere to attach" from "probably wrong".

    It DELEGATES rather than reading the patch itself, and that is the whole
    point of the function. Its own reader knew only `+++ b/`, so a DELETION —
    whose new side is `/dev/null` — left the path at the PREVIOUS file and lent
    it the deleted file's lines; the same blindness appended every following
    `--- a/<path>` header into the previous hunk as content, handing the model
    text to quote verbatim that the change does not contain. Measured on real git
    bytes 2026-09-08 (three files, the deletion between two edits): B read
    `a_keep.py / a_keep.py / c_keep.py` where the shared reader read
    `a_keep.py / b_gone.py / c_keep.py`.

    The cause was not the missing branch — it was ONE idea with TWO
    implementations, one of them untested, and the knowledge sat twenty lines
    away in `_patch_files`. Gate:
    `tests/unit/test_mcp_server/test_a_deleted_file_does_not_lend_its_lines_to_its_neighbour.py`.
    """
    return [
        {"file_path": hunk.file_path, "new_start": hunk.new_start,
         "lines": list(hunk.lines)}
        for hunk in parse_hunks(patch)
    ]


def _render_second_pass(outcome: dict[str, Any]) -> str:
    """One line saying whether these findings were checked a second time.

    Rendered because the READER acts on it. An agent holding a review decides
    whether to act on it and whether to put it in front of anyone else, and
    "nothing was removed" means two opposite things: the filter looked and found
    the findings sound, or nobody looked. A field computed and not rendered is the
    same defect one hop later.
    """
    second = outcome.get("second_pass")
    if second is None:
        return (
            "  second pass: NOT RECORDED — this answer predates the check, so "
            "whether these findings were verified is unknown."
        )
    if second.get("outcome") == "performed":
        removed = second.get("dropped_by_model", 0) or 0
        mech = second.get("dropped_mechanically", 0) or 0
        return (
            f"  second pass: checked — {removed} refuted by the change, "
            f"{mech} quoted code that is not in it."
        )
    return (
        f"  second pass: NOT DONE — {second.get('reason', 'no reason given')}\n"
        "  These findings were not verified against the change. Read them as "
        "unchecked, and do not publish them anywhere without looking yourself."
    )


#: The state names, taken from the enum the gateway renders them FROM rather than
#: written here as literals. `_run_state` in `api_gateway/routes/review.py` answers
#: with `member.name`, so a rename on that enum reaches this module instead of
#: silently making every comparison below false — which would read as a run that is
#: forever neither finished nor failed.
_RUNNING = str(ReviewRunState.RUNNING.name)
_COMPLETED = str(ReviewRunState.COMPLETED.name)
_FAILED = str(ReviewRunState.FAILED.name)
_UNKNOWN = str(ReviewRunState.UNKNOWN.name)

class _RunReader(Protocol):
    """The one call `_collect_run` makes, named rather than left as `Any`.

    Structural on purpose: a test drives the poll loop with a double, and the
    loop's whole job is to keep asking, so what it asks WITH is the only thing
    worth pinning. Written as a Protocol rather than the concrete client so that
    double is a legal argument, and rather than `Any` so a rename of
    `get_review_run` fails here instead of at the first live call.
    """

    async def get_review_run(
        self, project_id: str, run_id: str,
    ) -> dict[str, Any]: ...


async def _collect_run(
    client: _RunReader,
    project_id: str,
    run_id: str,
    *,
    ceiling_seconds: float,
) -> dict[str, Any]:
    """Read a dispatched review back until it stops running, or until the ceiling.

    The loop is `mcp_server.run_collect.collect_run`, shared with the knowledge import: the first
    read costs no wait, every wait is clamped to what is left, and a `RUNNING` answer back from
    here means the ceiling was reached — never that the run failed.
    """
    return await collect_run(
        lambda: client.get_review_run(project_id, run_id),
        running=_RUNNING,
        ceiling_seconds=ceiling_seconds,
    )


def _not_completed(handle: dict[str, Any], read: dict[str, Any] | None) -> str | None:
    """What to say when there is no COMPLETED run to report, or None when there is.

    ONE implementation for both roads. They differ in what a finished run MEANS —
    a line review stores its verdicts, a supplied diff has no line to store on —
    and not at all in what "did not start", "started and broke", "no record" or
    "still going" mean. Two copies of these branches would drift, and the drift
    would be invisible: each reads correctly on its own.
    """
    reason = handle.get("unavailable_reason") or ""
    if reason:
        return (
            "The review DID NOT START.\n"
            f"  cause: {reason}\n"
            "  This says nothing about whether the change is clean — it says the "
            "answer is unknown. Do not read the absence of findings as a result."
        )

    run_id = handle.get("run_id") or ""
    if not run_id:
        return (
            "The dispatch answered with neither a run id nor a reason.\n"
            "  Nothing was reviewed, and nothing can be collected. Report this: "
            "the dispatch is expected to produce one or the other, never neither."
        )

    if read is None:
        return (
            f"The review was dispatched as {run_id} and never read back.\n"
            "  Treat this as unknown rather than clean, and report it."
        )

    state = str(read.get("state") or "")
    if state == _FAILED:
        return (
            f"The review STARTED and did not finish (run {run_id}).\n"
            f"  cause: {read.get('failure_reason') or 'no reason given'}\n"
            "  It got far enough to be dispatched, so this is not about your "
            "material. Nothing was judged, and nothing here is a verdict."
        )

    if state == _UNKNOWN:
        return (
            f"Council has no record of run {run_id}.\n"
            "  That is not 'it never started': the work may have been done and its "
            "answer put out of reach. Calling again re-checks rather than "
            "re-reviews — the run is addressed by the CONTENT of the change, so an "
            "identical patch re-attaches to the same run instead of paying for a "
            "second one."
        )

    if state == _RUNNING:
        return (
            f"The review is STILL RUNNING (run {run_id}).\n"
            "  This call stopped waiting; the run did not stop. Nothing here is a "
            "verdict, and an empty findings list would be the wrong reading.\n"
            "  Call this tool again with the same patch to collect it: the run is "
            "addressed by the content of the change, so an identical call "
            "re-attaches to this run rather than paying for a second review."
        )

    if state != _COMPLETED:
        return (
            f"Run {run_id} came back in state {state or 'nothing at all'}.\n"
            "  Treat this as unknown rather than clean, and report it: the read is "
            "expected to answer RUNNING, COMPLETED, FAILED or UNKNOWN."
        )
    return None


def _coverage_lines(coverage: Mapping[str, Any], *, subject: str) -> list[str]:
    """What the run judged, counted by what happened to each unit, with every reason.

    The count is NOT the number selected. Measured live 2026-09-22: a run whose one
    unit failed in the orchestrator's prologue printed "Reviewed 1 unit(s)" — the
    selected count under the word "Reviewed" — and dropped `reasons`, the one field
    saying why nothing was judged. Both roads render through this, so they cannot
    disagree about which number is which.
    """
    selected = coverage.get("selected", 0)
    lines = [
        f"Selected {selected} unit(s) of {subject}: {coverage.get('checked', 0)} checked, "
        f"{coverage.get('reused', 0)} reused, {coverage.get('failed', 0)} failed, "
        f"{coverage.get('waived', 0)} waived — {coverage.get('verdict', 'unknown')}.",
        f"  coverage: {_render_rate(coverage.get('rate'), selected, coverage.get('unmeasurable_reason', ''))}",
    ]
    # The only place the agent learns WHO judged: the reviewer is the project's
    # setting, not an argument (ADR-165). Absent from an older review-service, and
    # then left unsaid rather than filled with a default nobody recorded.
    if reviewer := coverage.get("reviewer_model"):
        lines.append(f"  reviewed by: {reviewer}")
        # Who the model gateway said ANSWERED, when it was another model (ADR-166): the
        # agent acts on these findings and must not take them for the chosen reviewer's.
        # Nothing when the chosen model answered, or nobody said — unknown is not a mismatch.
        answered = coverage.get("answered_by") or {}
        for model, units in sorted(answered.items()):
            if model != reviewer:
                lines.append(
                    f"  answered by: {model} ({units} unit{'' if units == 1 else 's'}) — "
                    "not the model the project chose",
                )
    reasons = coverage.get("reasons") or {}
    if reasons:
        lines.append("  units not judged, and why:")
        for reason, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0])):
            lines.append(f"    {count} × {reason}")
    return lines


def _nothing_raised(coverage: Mapping[str, Any], clean: str) -> str:
    """The sentence for an empty findings list — which is a verdict only over what was judged.

    `clean` is the road's own wording for the case where every selected unit was
    judged. Where NONE was, the empty list is the absence of a review and is said to
    be; where some were not, the sentence is limited to the ones that were.
    """
    judged = coverage.get("checked", 0) + coverage.get("reused", 0)
    if judged == 0:
        return (
            "  NOTHING WAS JUDGED — this is not a clean review. Every selected unit is "
            "listed above with the reason it was not judged."
        )
    if coverage.get("failed", 0):
        return (
            f"  Nothing was raised in the {judged} unit(s) that were judged; the others "
            f"were not judged, and why is listed above."
        )
    return clean


def _findings_lines(findings: Sequence[Mapping[str, Any]], register: RegisterCheck | None) -> list[str]:
    """The findings of a finished run, each with where it stands and what the defect register says of it (DF-7.6).

    One loop for both roads: they differ in what a finished run means, not in how a finding reads.
    """
    lines = [f"  {len(findings)} finding(s):", *(register.header() if register else [])]
    for index, finding in enumerate(findings):
        places = finding.get("places") or []
        where = ", ".join(
            f"{p.get('file_path', '?')}:{p['line']}" if p.get("line")
            else str(p.get("file_path", "?"))
            for p in places
        ) or "no place — about the change as a whole"
        lines.extend(_render_finding(finding, where=where))
        if register:
            lines.extend(register.lines_for(index))
    return lines


async def _register_check(client: Any, project_id: str, read: dict[str, Any] | None) -> RegisterCheck | None:  # noqa: ANN401
    """The register's word on a finished run's findings; ``None`` for a run with no finding or no result to judge."""
    if read is None or str(read.get("state") or "") != _COMPLETED:
        return None
    return await check_findings(client, project_id, (read.get("result") or {}).get("findings") or [])


def _render_run(
    handle: dict[str, Any], read: dict[str, Any] | None, register: RegisterCheck | None = None,
) -> str:
    """What the dispatch and the collection together say, with the two kept apart.

    The order of these branches is the contract, not a preference, and the first
    split is the one this road exists for: the HANDLE says whether a run started,
    the READ says what became of one that did. "Could not start" and "started and
    broke" send a reader to different places — the first is ours, the second may be
    the change's — so they are never folded into one sentence.

    Then, on the read: `FAILED` carries its cause, `UNKNOWN` is not "it never
    started", and `RUNNING` means this call stopped waiting rather than that
    anything is wrong. Only `COMPLETED` reaches the report below, where `coverage`
    says what was judged, `stored` says whether the next run will find it, and
    `degraded` says the run paid full price for a reason unrelated to either. A
    render folding any pair answers one question with another's answer — and the
    reader here is an agent deciding whether to commit.

    `hunks_unreadable` is deliberately NOT rendered: only `ReviewBranch` can set
    it, because there the hunks are fetched after the answers, so on this road it
    is structurally always false and printing it would offer a reassurance nothing
    computed.
    """
    unfinished = _not_completed(handle, read)
    if unfinished is not None:
        return unfinished
    assert read is not None  # noqa: S101 - narrowed by `_not_completed`
    run_id = handle.get("run_id") or ""

    outcome = read.get("result")
    if outcome is None:
        return (
            f"Run {run_id} reports it COMPLETED and carries no result.\n"
            "  Treat this as unknown rather than clean, and report it: a completed "
            "run is expected to carry what it found."
        )

    coverage = outcome.get("coverage")
    if coverage is None:
        return (
            "The run produced no coverage and no reason for it.\n"
            "  Treat this as unknown rather than clean, and report it: the run "
            "path is expected to produce one or the other, never neither."
        )

    lines = _coverage_lines(coverage, subject="this change")
    if not outcome.get("stored", False):
        lines.append(
            "  NOT STORED: the ledger did not reach the graph, so the next run "
            "re-does this work and this line must not be reported as reviewed.",
        )
    if outcome.get("degraded"):
        lines.append(f"  cost: {outcome['degraded']}")
    lines.append(_render_second_pass(outcome))

    findings = outcome.get("findings") or []
    if not findings:
        lines.append(_nothing_raised(coverage, "  Nothing was raised."))
        return "\n".join(lines)

    lines.extend(_findings_lines(findings, register))
    return "\n".join(lines)


@mcp.tool()
async def review_local_changes(  # noqa: PLR0913
    project: str,
    base_sha: str,
    patch: str,
    numstat: str,
    repo: str = "",
    remote: str = "",
) -> str:
    """Call BEFORE committing, to have Council review the change you are about to make.

    Reviews UNCOMMITTED work. The patch and its `--numstat` travel WITH the call,
    because this is the one source where Council never saw the tree the delta was
    measured on.

    Returns the run's coverage and findings, or a NAMED refusal. It never answers
    "clean" for a review that did not happen — an empty findings list is the
    strongest claim this surface makes, and it is reachable only from a run that
    judged the material.

    The run is DISPATCHED and then collected, so no single request has to outlive
    it. On a long change this call can therefore come back saying the review is
    still running: that is not a failure and not a verdict. Call again with the
    same patch to collect it — the run is addressed by the CONTENT of the change,
    so an identical call re-attaches to the same run rather than paying for a
    second review.

    Refuses when the material does not describe itself: a patch omitting a file
    its own numstat declares is truncated, and a verdict over a truncated delta
    would cover less than it claims with nothing saying so.

    There is no `branch` argument, and its absence is load-bearing rather than an
    omission: the line is MEASURED from the working tree that reported it, because
    a branch stated from memory was wrong nine times in ten and a review filed
    against the wrong line is reused as "already reviewed" forever. A tree nobody
    measured is a refusal here, not a default.

    There is no `session_id` argument either (removed 2026-09-17): which session and
    tree are calling is read from the request headers the session bridge sets, and a
    stated one is the same recollection one level up.

    Nor a model: the reviewer and its language are the project's choice (Settings >
    Code review), and the answer names the model that judged.

    Args:
        project: Project name or UUID.
        base_sha: The commit the change is measured from: `git rev-parse HEAD` in your
            checkout, the base the collector below measures against.
        patch: The change itself: what `~/.claude/hooks/ai-council-bin/council-hooks
            local-review-material` (`council-hooks.exe` on Windows; Council's installer puts it
            there) prints, run in your checkout, before its line `===NUMSTAT===`. It carries
            staged, unstaged AND untracked work against HEAD; a hand-made `git diff HEAD` leaves
            every new file out of the review. No program there means Council's hooks are not
            installed on this machine: say so rather than build the material by hand.
        numstat: What the same run prints after its line `===NUMSTAT===`: the files the patch
            must carry.
        repo: The repository the change belongs to — its name as `list_projects` prints it,
            or its id. Leave it empty when the project has one repository, or send `remote`
            instead. When the choice cannot be made, the answer lists the project's
            repositories to pass back.
        remote: `git remote get-url origin` in your checkout; Council picks the forge
            repository it spells. A local repository is never matched by remote — its
            address is a path on Council's disk — so name it with `repo`.
    """
    # The proxy in front of this server counts the WHOLE call, and the base check below
    # may wait minutes before the poll starts — so the poll is sized from what is left.
    started = time.monotonic()
    client = get_client()
    project_id = await resolve_project(project)

    # FIRST, before the clone is deepened or the model is asked for anything: a run
    # that cannot name its line has nowhere safe to put the verdicts it would
    # produce, so refusing here costs the caller a message and refusing later
    # costs them a fetch.
    line = await review_branch(client, project_id)
    if not line.usable:
        return (
            "Council could not tell which line this change belongs to.\n"
            f"  cause: {line.refusal_reason}\n"
            "  Nothing was reviewed."
        )

    project_row = await client.get_project(project_id)
    repositories = project_row.get("repositories") or []
    repo_id, not_selected = _select_repository(repositories, repo=repo, remote=remote)
    if not repo_id:
        # Refused BEFORE the base check: a check against a repository nobody chose
        # would fetch one the change may not belong to, and its refusal would then
        # name that fetch instead of the missing choice.
        return (
            "Council could not tell which repository this change belongs to.\n"
            f"  cause: {not_selected}\n"
            "  Nothing was reviewed. Pass `repo` as one of this project's "
            "repositories:\n"
            f"{_indented(repository_listing(repositories), '  ')}"
        )

    bases = await client.resolve_review_bases(project_id, repo_id, wanted=[base_sha])
    # Each refusal below is a FINISHED sentence from the orchestrator — it names what
    # failed, says nothing was reviewed and, where it knows, the next step — so it is
    # printed whole and not wrapped in a second verdict. What this layer adds is the
    # one thing the caller cannot read off the sentence: whose move it is.
    if bases.get("unaddressable_reason"):
        # The project's configuration in Council — no path, no clone URL, no owner.
        # Neither the caller's diff nor our machinery; telling them "our side" sends
        # them to wait for a fix nobody is making.
        return (
            "Council has no way to fetch this repository.\n"
            f"{_indented(bases['unaddressable_reason'])}\n"
            "  The fix is in the project's configuration in Council, not in your diff."
        )
    if bases.get("unreadable_reason"):
        # NOT a refusal about the caller's sha: we could not look. Keeping the two
        # apart is the entire point of the answer's separate keys upstream — the
        # other reading tells a developer their sha is wrong when the truth is ours.
        return (
            "Council could not check whether your base exists in its checkout.\n"
            f"{_indented(bases['unreadable_reason'])}\n"
            "  This is on Council's side, not in your diff."
        )

    try:
        accepted = accept_material(
            patch=patch,
            numstat=numstat,
            base_sha=base_sha,
            resolvable_shas=frozenset(bases.get("resolvable") or ()),
            granted=True,
        )
    except LocalReviewRefusedError as exc:
        detail = exc.detail
        if exc.refusal is Refusal.BASE_NOT_RESOLVED and bases.get("unresolved_reason"):
            # Carry the LIMIT the orchestrator dug to. "Not found" without it
            # cannot be acted on: it reads as "your sha is wrong" when the truth
            # may be that our clone is shallow.
            detail = f"{detail} ({bases['unresolved_reason']})"
        return f"Material refused — {exc.refusal.value}.\n  {detail}"

    handle = await client.run_review(
        project_id, repo_id, line.branch,
        # The commit this diff applies to, which the check above has just shown the
        # review clone can see — the reviewer stands there, not on the line's
        # watermark (a line with no overlay has none).
        base_sha=base_sha,
        files=_wire_files(accepted.files),
        hunks=_hunks_from_patch(patch),
    )
    if not handle.get("run_id"):
        # Nothing to collect, and asking anyway would be worse than not asking: an
        # id nobody minted reads back as UNKNOWN, turning "never started" into
        # "started and lost" — the one confusion that costs a whole second review.
        return _render_run(handle, None)

    read = await _collect_run(
        client,
        project_id,
        handle["run_id"],
        # The FILE count, deliberately: the run budget blesses an upper bound in
        # its own docstring, because a group is one or more files of one directory
        # and groups therefore never outnumber files. This caller holds the file
        # list and not the grouping, and over-estimating lengthens a liveness
        # ceiling — the safe direction.
        #
        # `review_poll_ceiling_seconds`, not the run budget itself: the budget has
        # no upper bound, and past ~8 groups it exceeds what the proxy in front of
        # this server holds one request open for. Waiting past that hands the agent
        # a transport error in place of the sentence the renderer had ready.
        ceiling_seconds=review_poll_ceiling_seconds(
            len(accepted.files), spent_seconds=time.monotonic() - started,
        ),
    )
    return _render_run(handle, read, await _register_check(client, project_id, read))


def _render_supplied(
    handle: dict[str, Any], read: dict[str, Any] | None, register: RegisterCheck | None = None,
) -> str:
    """What a supplied-diff review produced, with what it CANNOT say said first.

    The class of the run is printed beside its result, because a reader who is
    handed findings and coverage will otherwise credit this report with a
    completeness it does not have.

    The states BEFORE a result — did not start, started and broke, no record,
    still going — are `_not_completed`'s, shared with the line road: they mean the
    same thing on both, and two copies would drift invisibly. What differs is only
    what a FINISHED run means here, and that is the part below: nothing is stored
    because there is no line to store on, so `_render_run` cannot be reused — it
    prints `stored` and `degraded`, and "not stored" on this road is the contract
    rather than a fault, which would send a reader to look for a broken write.
    """
    unfinished = _not_completed(handle, read)
    if unfinished is not None:
        return unfinished
    assert read is not None  # noqa: S101 - narrowed by `_not_completed`

    run_id = handle.get("run_id") or ""
    outcome = read.get("result")
    if outcome is None:
        return (
            f"Run {run_id} reports it COMPLETED and carries no result.\n"
            "  Treat this as unknown rather than clean, and report it: a completed "
            "run is expected to carry what it found."
        )

    coverage = outcome.get("coverage")
    if coverage is None:
        return (
            "The run produced no coverage and no reason for it.\n"
            "  Treat this as unknown rather than clean, and report it: the run "
            "path is expected to produce one or the other, never neither."
        )

    lines = [
        *_coverage_lines(coverage, subject="a diff you supplied"),
        "  Nothing was stored: this diff belongs to no line of development, so "
        "the verdicts cannot be reused and this is not a fault.",
        _render_second_pass(outcome),
    ]

    findings = outcome.get("findings") or []
    if not findings:
        lines.append(_nothing_raised(
            coverage,
            "  Nothing was raised — about the part you sent. That is not the same "
            "as a clean change.",
        ))
        return "\n".join(lines)

    lines.extend(_findings_lines(findings, register))
    return "\n".join(lines)


@mcp.tool()
async def review_supplied_diff(
    project: str,
    patch: str,
) -> str:
    """Use when you hold a patch that belongs to no branch Council knows.

    A colleague's paste, an email, a file, a tree Council has never seen. Prefer
    `review_local_changes` whenever the work is in a
    checkout Council knows: that road measures the delta with `git`, stores the
    verdicts, and reuses them on the next run. This one can do none of that.

    What comes back is judged against the PROJECT's rules and carries the same
    findings any run produces. What it will never carry is a coverage figure: you
    composed the file list, so a percentage would report the share of what you
    chose to send, not the share of the change. Council cannot know what the patch
    left out, and no later run can find out — so the report says "not measurable"
    rather than "100%".

    Rules are resolved against the project's base graph. A file that exists only
    on some branch will not get the rules bound to it there.

    The reviewer and its language are the project's choice (Settings > Code review);
    no argument names them.

    Args:
        project: Project name or UUID whose rules the patch is judged against.
        patch: A unified diff — `git diff` output with its `diff --git` or `--- / +++`
            headers intact. A patch without them names no files and is refused.
    """
    client = get_client()
    project_id = await resolve_project(project)

    files = sorted(parse_patch_files(patch), key=lambda f: f.path)
    if not files:
        # A patch nobody can read is not an empty change. Answering "nothing was
        # raised" here would be the strongest claim this surface makes, over
        # material that never reached a reviewer.
        return (
            "Nothing was reviewed: no file headers were found in the patch.\n"
            "  Send a unified diff — `git diff` output, with its `diff --git` or "
            "`--- / +++` headers intact. A patch body without them names no files, "
            "and an empty result here would read as a clean review."
        )

    handle = await client.review_supplied_diff(
        project_id,
        files=_wire_files(files),
        hunks=_hunks_from_patch(patch),
    )
    if not handle.get("run_id"):
        # The same branch the line road takes, and for the same reason: an id
        # nobody minted reads back as UNKNOWN, turning "never started" into
        # "started and lost".
        return _render_run(handle, None)

    read = await _collect_run(
        client,
        project_id,
        handle["run_id"],
        # The FILE count the CALLER sent. Over-estimating lengthens a liveness
        # ceiling, which is the safe direction; under-estimating would abandon a
        # healthy run, which is the loss this whole road was changed to stop.
        #
        # Capped at what the proxy holds: past that the transport cuts the call and
        # the agent gets a connection error instead of "STILL RUNNING — call again
        # with the same patch", which is this road's own loss one hop further out.
        ceiling_seconds=review_poll_ceiling_seconds(len(files)),
    )
    return _render_supplied(handle, read, await _register_check(client, project_id, read))
