"""The ``run_review_group`` Temporal activity — one model pass over one review group.

The fifth service job on the host ``agent-job-worker``, added as a single module
with zero edits to any shared worker file, per the extension recipe in the handoff
note ``knowledge/note/981413ba6a1e4857b4b5c26d3db9da70``.

## Two postures, and the group's own fields decide which one it gets

**SIGHTED** (``material_segments`` non-empty) — the reviewer's cwd is a plain checkout
of the reviewed commit (``checkout_segments``, written by the orchestrator for this run)
and it holds read-only tools plus the project graph over MCP. The DIFF is read out of the
review clone next to it (``material_segments``), which is a git repository holding `.git`
and nothing else — and until 2026-09-22 that clone WAS the cwd, so every "sighted" pass
stood in an empty directory while its prompt promised the whole module.
This is the posture for every source that HAS a tree, which the design says is four
of five (§3, "Council always assembles the reviewer's tree"), and it is what block B3
means by "the model needs tools".

**BLIND** (no segments) — a throwaway cwd, no tools, no MCP. Correct for exactly one
source: a diff supplied by the caller (I4), where no tree exists BY CONSTRUCTION.

The two are not a preference. A prompt that promises tools the run did not grant is
the measured half of ADR-050 — the model either refuses without trying or promises
confidently and dies on the gate — so ``review_instruction(in_tree=..., language=...)`` composes
the text from the same fact that decides the tool surface, and the identity that
signs it reads that same fact one service over.

**What the tools do NOT change: the quote still comes from the diff.** Placement is
`review_service.domain.anchoring` matching the fragment against the hunks, and a
quote from a file the change never touched has nowhere to land. Investigation buys
the model UNDERSTANDING — the rest of the function, the callers, the rules already
written — and buys the placement nothing, which is why that guard survives intact.

This job still WRITES nothing. Its allowlist carries no Bash, no Write, no Edit and
not one knowledge-write tool, which is what keeps ``bypassPermissions`` safe on it.

## The answer is an object, judged here for two things and read elsewhere for the rest

The answer is the object the CLI validated against `review_output_schema()` and put
in the run's `result.structured_output` (ADR-138) — not the model's text, which may be
prose around it. The activity hands it on as JSON text, so the one reader of the
FINDINGS stays where it was: `review_service.domain.reply` reads them per item (an
unreadable entry costs that entry, not the pass) and `review_service.domain.turn`
records the units. Nothing here parses a finding; two readers of one answer drift.

Two judgements happen here, because only here can a failed one still be corrected:

* refusal — the words beside the object, through the project's one detector
  (`agent_runner.schema_answer`): under a schema a declining model can only emit the
  empty object, which reads as "checked, nothing wrong";
* coverage — every file the group was given carries a verdict in `examined`
  (ADR-142), read through `read_declarations`, the SAME reader review-service calls, so
  the two sides cannot disagree about what counts as declared. A silent file costs one
  correction, then the group.
"""
from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ai_council_shared.agent_budgets import REVIEW_GROUP_BUDGET_SECONDS
from ai_council_shared.agent_job_contract import (
    REVIEW_ALLOWED_TOOLS,
    REVIEW_EXAMINED_KEY,
    REVIEW_FINDINGS_KEY,
    REVIEW_LANGUAGES,
    REVIEW_REPLY_CAP_BYTES,
    ReviewGroupInput,
    ReviewVerdict,
    read_declarations,
    render_material,
    review_answer_wire_bytes,
    review_instruction,
    review_output_schema,
    wrap_review_answer,
)
from ai_council_shared.git_branches.changes import diff_hunks
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.review_checkout import CHECKOUT_DEPTH
from ai_council_shared.staging import (
    REVIEW_CHECKOUT_AREA,
    REVIEW_MATERIAL_AREA,
    REVIEW_RULES_AREA,
    StagingArea,
)
from temporalio import activity

from agent_job_worker import agent_runner
from agent_job_worker.config import settings
from agent_job_worker.contract import require_contract
from agent_job_worker.mcp_access import write_mcp_config
from agent_job_worker.registry import register_host_activity

logger = logging.getLogger(__name__)

#: The agent's own wall-clock allowance — the innermost clock, from which the
#: dispatching workflow's ``start_to_close`` derives (see `agent_budgets`).
REVIEW_TIMEOUT_SECONDS = REVIEW_GROUP_BUDGET_SECONDS

#: The key the agent must put its findings under — read from the SHARED contract,
#: never declared here. This module puts it in the prompt and validates the reply
#: against it; `review_service.domain.reply.read_reply` reads the array back out.
#: Two literals agree until one is edited, and the failure is silent.
FINDINGS_KEY = REVIEW_FINDINGS_KEY


class ReviewGroupError(RuntimeError):
    """Raised when the pass cannot produce a reply at all.

    Only two causes: the runner could not be run (spawn failure, timeout), or the
    group was unaddressable. A model that answered and found nothing is NOT this —
    "I looked and found nothing" is an answer, and filing it as a failure would make
    a clean file indistinguishable from one nobody reviewed.
    """


#: Where the reviewer reaches the MCP server FROM THE HOST. Same constant and same
#: reason as the ingest job: this worker runs outside compose, so it dials the
#: published port rather than a service name.


def _require_units(job: ReviewGroupInput) -> None:
    """Refuse a group with nothing in it, before anything is spent on it.

    One implementation with two callers rather than two checks: the activity asks
    first, because the material read that follows would otherwise report an empty
    group as an unreadable RANGE, and the prompt builder asks because its own
    contract promises it. A second copy of the sentence would drift from this one.
    """
    if not job.units:
        msg = "a review group must carry at least one unit"
        raise ReviewGroupError(msg)


def build_review_prompt(job: ReviewGroupInput, *, material: str) -> str:
    """Assemble the pass's prompt from the group's rules and its MATERIAL.

    The material arrives already rendered rather than being composed here, because
    on the branch road it does not travel at all: the units come with empty hunks
    and `_read_material` reads them out of the checkout this worker stands in. One
    place decides what a group is judged on; a builder that could ALSO fall back to
    the units would be a second answer to that question, and the two would differ
    exactly on the road where the units are empty by design.

    Raises ``ReviewGroupError`` on a group with no units — there is nothing to
    review, and spending a model run to be told so is the one outcome worth
    refusing before it starts.

    A group with no RULES is NOT refused, and that asymmetry is deliberate: it is a
    legitimate state (a project that has written no review-audience conventions),
    and the run must be able to report "reviewed against nothing" rather than
    silently look like a review. What that means for coverage is the caller's to
    say — this module only refuses to guess.
    """
    _require_units(job)

    rules = "\n".join(f"  {i + 1}. {r.strip()}" for i, r in enumerate(job.rules))
    files = "\n".join(f"  - {u.path} ({u.operation})" for u in job.units)
    # The instruction is COMPOSED from the same fact that decides the tool surface,
    # never picked independently — see the module docstring on ADR-050. The identity
    # that signs it one service over derives `in_tree` from the same field.
    parts = [
        review_instruction(in_tree=bool(job.material_segments), language=job.language),
        f"Directory under review: {job.anchor or '(the repository root)'}",
    ]
    if job.material_segments:
        # No PATH here on purpose: the agent's cwd already IS the tree, so naming it
        # would put a host filesystem path into a prompt that does not need one — and
        # the two sides address this checkout by different paths anyway.
        parts.append(where_the_reviewer_stands(job))
    parts += [
        "Files:\n" + files,
        "Rules:\n" + (rules or "  (none — report nothing on rule grounds)"),
        "Diff:\n" + (material or "(the listed files carry no hunks)"),
    ]
    return "\n\n".join(parts)


def where_the_reviewer_stands(job: ReviewGroupInput) -> str:
    """What the tree under the reviewer IS, relative to the change it judges.

    Two roads write the tree at ``head_sha`` and mean different things by it, and the
    model cannot tell them apart by looking:

        a range (base != head)   the branch road: the tree is the head, so the change
                                 below is ALREADY in these files
        one commit (base == head) a caller's diff over its base (source I5): the tree
                                 is the base, so these files show the code BEFORE it

    A reviewer told the wrong one reads a line the diff adds, does not find it on
    disk, and concludes the change is broken — or reads the old line and reviews code
    the change already replaced.

    **A third state is refused, not described:** a missing end. With no head there is
    no commit to name, and with no base there is no telling whether the change is on
    disk, so every sentence this could compose would be false. It is reachable only
    when the group's ends and the workflow's tree come from two places — which they
    did until 2026-09-23 (the group read the overlay watermark, the tree the address),
    and a caller's diff over a base line then read "at commit , the head of the
    reviewed range; the change is ALREADY applied" while it stood BEFORE the change.
    The material read cannot catch it on that road: the hunks travel, so git is
    asked nothing.

    Raises ``ReviewGroupError`` for that state, before any model is spent.
    """
    if not job.base_sha or not job.head_sha:
        msg = (
            f"the group under {job.anchor or '(the repository root)'} stands in a "
            f"checkout but names no commit for one end of its change (base "
            f"{job.base_sha[:12] or 'missing'}, head {job.head_sha[:12] or 'missing'}), "
            f"so the reviewer could not be told whether the change is in the tree it "
            f"reads. Nothing was reviewed"
        )
        raise ReviewGroupError(msg)
    if job.base_sha == job.head_sha:
        return (
            f"Your working directory is a checkout of this repository at commit "
            f"{job.head_sha[:12]}, the commit the diff below APPLIES TO. The change is "
            f"NOT applied in these files: they show the code before it. Paths below "
            f"are relative to your working directory."
        )
    return (
        f"Your working directory is a checkout of this repository at commit "
        f"{job.head_sha[:12]}, the head of the reviewed range. The change below is "
        f"ALREADY applied in these files. Paths below are relative to your working "
        f"directory."
    )


#: How many undeclared files a correction names before it says "and N more". Enough to
#: act on; a group is at most `MAX_UNITS_PER_CALL` files, so the list stays readable.
_UNDECLARED_NAMED = 5


def validate_review_reply(
    stdout: str, *, paths: Sequence[str],
) -> tuple[str, str | None]:
    """The runner's REQUIRED validator: is this reply worth handing on?

    Returns ``(reply, problem)``. A problem string asks `run_agent` for one
    correction; ``None`` hands ``reply`` on as the answer.

    **The answer is the OBJECT, not the text.** The run is started with
    ``--json-schema`` (`review_output_schema`), and the CLI delivers the schema-valid
    object in the result event's ``structured_output`` whatever the model writes around
    it. Measured on claude 2.1.280 in this posture, with a prompt asking for prose
    first: two paragraphs of text, a Read, then the CLI's ``StructuredOutput`` tool —
    and NO JSON anywhere in the text. The validator that searched the text for
    ``{"findings": …}`` would therefore have refused a perfect answer, and it is the
    class the live runs kept hitting (a correct review in prose, four first attempts
    in six, `knowledge/decision/9f9aad32…`). The reply handed on is that object,
    re-serialised, so review-service's single reader reads what it always read.

    **The refusal is still judged by the model's WORDS**, because the schema changes
    what a declining model emits: it has to produce `{"findings": []}` — the shape of
    the strongest claim this system makes. `agent_runner.schema_answer` judges that
    where it reads the object, so this validator only names the refusal in the
    reviewer's terms; the other two problems (no object, no array) arrive already
    worded. An EMPTY findings array passes — it is the ordinary clean result.

    **And every file the call was given carries a verdict** (``paths``, no default: a
    caller that could omit them would validate against nothing). Measured 2026-09-23 on
    this path: a reviewer with nothing it could judge answered `{"findings": []}` with not
    one word, and it was accepted as a clean review. The object alone makes "I could not
    judge this" and "judged, nothing wrong" the same bytes, so the reply declares per
    file (`REVIEW_EXAMINED_KEY`), and a file it leaves out earns the one correction.
    `could_not_review` PASSES — it is an honest answer, and review-service records that
    unit as failed with the reviewer's reason. Coverage is read by the contract's
    `read_declarations`, the same reader review-service uses, so the two cannot disagree
    about what counts as declared.
    """
    answer = agent_runner.schema_answer(stdout, array_key=FINDINGS_KEY)
    if answer.refused:
        return answer.words, "the model refused rather than reviewing"
    if answer.problem:
        # Hand back what was JUDGED, for the record a person reads: the object when
        # one came back — under the schema the model often writes no prose at all,
        # so its words would read as "the reply was empty" about a reply that was
        # an object of the wrong shape — and the words when no object did.
        judged = (
            answer.words if answer.value is None
            else json.dumps(answer.value, ensure_ascii=False)
        )
        return judged, answer.problem
    reply = json.dumps(answer.value, ensure_ascii=False)
    missing = read_declarations(
        answer.value.get(REVIEW_EXAMINED_KEY) if isinstance(answer.value, dict) else None,
    ).undeclared(paths)
    if missing:
        named = ", ".join(missing[:_UNDECLARED_NAMED])
        more = (
            f" and {len(missing) - _UNDECLARED_NAMED} more"
            if len(missing) > _UNDECLARED_NAMED else ""
        )
        return reply, (
            f"the object gives no `{REVIEW_EXAMINED_KEY}` verdict for {len(missing)} of the "
            f"{len(paths)} file(s) it was given ({named}{more}); every file needs one — "
            f"`{ReviewVerdict.REVIEWED}`, or `{ReviewVerdict.COULD_NOT_REVIEW}` with the reason"
        )
    return reply, None


class _RejectedReply:
    """Remembers the text the validator last refused, so the run can show it.

    ## What it does NOT do

    It reaches an OPERATOR only on a run that failed. On a run the retry rescued
    the excerpt goes to this worker's log and no further, because the run-level
    address for it is `coverage.reasons` — a field of causes — and a success has
    no cause to name. So the paired sample (a bad reply and a good one from one
    model on one input) is available to whoever can read `/tmp/ajw.log`, and to
    nobody looking at the product.

    `coverage.reasons` IS rendered, and that was verified rather than assumed:
    `LineReview.tsx` carries a `Reasons` component and branches on whether any
    exist, with `rule_reach` and `waived` as controls proving the sweep can find
    a drawn field. But it is rendered on the road that reads STORED state. A run
    that stores nothing — the supplied-diff road answers `stored: false` — puts
    the excerpt only in `GET /review-runs/{id}`, whose UI type carries `state`,
    `run_id` and `failure_reason` and nothing else.

    The RIGHT axis exists and is named `ReviewRunResult.degraded` — "a fact about
    the RUN's COST, not about its coverage… a degraded run is COMPLETE, it simply
    did work it might have reused" (`review_service/runner.py`). A rejected first
    attempt is exactly that: two model calls paid where one would have done.

    **But moving the excerpt there today would only rename the problem, and that
    is measured, not assumed.** `degraded` reaches the proto and the gateway
    schema and stops:

        proto / gateway schema        declares it
        ui/src, whole tree            0 occurrences
        ReviewRunRead (the UI's type) state, run_id, failure_reason — and nothing else

    The control that makes this absence a fact rather than a bad grep: `rule_reach`,
    a field known to be drawn, IS found by the same sweep in both the type and
    `ReviewPage.tsx`. A first control (`hunks_unreadable`) came back absent too,
    which is why a second was taken — one missing sibling cannot tell a narrow
    reader from a broken instrument.

    So the work is the READER, not the plumbing. And whoever builds it inherits a
    second duty: `degraded` today documents ONE producer ("reuse was turned off
    because the stored results could not be read"). A second producer without a
    reworded declaration makes the field a bag of two different cost events with
    nothing to tell them apart — the shape this project already paid for once with
    `origin` before `origin_scope`. Raised by the peer session `ai-council-2d`.

    It also holds only the LAST refusal of a call. Two rejected attempts leave
    the second; the first is gone. That is deliberate — the second is the one the
    failure message is about — but it means this instrument cannot show whether a
    model's two refusals differed.

    ## Why this exists, and why it is a WRAPPER rather than a change to the runner

    `CorrectedResult` carries the validator's complaint and NOT what came back, so
    "the model wrote prose", "it wrote JSON under other keys" and "the answer was
    truncated" are one indistinguishable outcome to everyone downstream. Measured
    2026-09-10: every review run of this project failed with `the reply carries no
    JSON object with a "findings" array`, twice including the self-correcting
    retry, and nothing anywhere held the evidence that would say which.

    `run_with_self_correction` is shared by five host jobs, so widening its result
    would change all of them for one job's diagnosis. The validator, by contrast,
    is passed IN by this activity — so this activity can wrap it and keep what it
    saw. Nothing else moves.

    ## The excerpt is bounded, and the bound is not decoration

    A reply can be the whole diff back. `_EXCERPT` characters is enough to tell
    prose from JSON — the discriminating question — and small enough that a run
    record stays readable. The text reaches the person who already owns the code
    it is about, which is why an excerpt is acceptable at all.
    """

    #: Enough to tell prose from a JSON object; not enough to quote a file back.
    _EXCERPT = 240

    def __init__(self, validate: Callable[[str], tuple[str, str | None]]) -> None:
        self._validate = validate
        self.last = ""

    def __call__(self, stdout: str) -> tuple[str, str | None]:
        text, problem = self._validate(stdout)
        if problem:
            # ONLY on refusal. Remembering an accepted reply would make this a
            # second reader of the model's answer, which the module docstring
            # promises there is not.
            self.last = text
        return text, problem

    def excerpt(self) -> str:
        """What the refused reply began with, or a sentence saying there was none.

        An empty string here is a FACT, not a gap: the validator hands back the
        object when one came back and the words when none did, so empty means the
        run produced NEITHER — and rendering that as silence would make "nothing
        came back" look like "we did not record it".
        """
        if not self.last:
            return "the reply was empty: no text and no object came back"
        head = self.last[: self._EXCERPT].replace("\n", " ")
        tail = "…" if len(self.last) > self._EXCERPT else ""
        return f"it began: {head}{tail}"


@dataclass(frozen=True)
class _Posture:
    """Where the reviewer stands and what it may reach.

    ``disposable`` is what keeps this type honest: a throwaway directory is ours to
    delete and a material checkout is NOT. Carrying the answer beside the path means
    the teardown reads one field instead of re-deriving the distinction — and getting
    that re-derivation wrong once would ``rmtree`` a clone the run does not own.
    """

    cwd: str
    allowed_tools: str = ""
    disposable: bool = True


def _named_rules(job: ReviewGroupInput) -> list[str]:
    """The bodies of the rules the group names, read from the ``review-rules`` staging area.

    Written there by the orchestrator before any group is dispatched (`stage_review_rules`),
    under a name derived from each rule's identity (`staging.staged_rule_name`) — so a name
    can only ever hold the body the unit was signed with. Every name must be read: a missing
    or empty body refuses the whole group before a model is spent, because judging against the
    rules that DID arrive would sign the unit with rules its model never saw.
    """
    if not job.rule_refs:
        return []
    area = StagingArea(Path(settings.clones_dir), REVIEW_RULES_AREA)
    texts: list[str] = []
    for name in job.rule_refs:
        where = area.contain(area.path(name))
        try:
            if where is None:
                msg = "the name leaves the staging area"
                raise OSError(msg)
            text = where.read_text(encoding="utf-8")
        except OSError as exc:
            raise ReviewGroupError(
                f"the rule {name} this group is judged against is not staged where the "
                f"worker reads it ({area.path(name)}): {exc}. Nothing was reviewed. Next "
                f"step: run the review again — the orchestrator stages every rule a dispatch "
                f"names before it sends it; if it repeats, check that {REVIEW_RULES_AREA} "
                f"under {settings.clones_dir} is the same volume the stack writes (the "
                f"bind mount of ~/.ai-council/clones)",
            ) from exc
        if not text.strip():
            raise ReviewGroupError(
                f"the rule {name} this group is judged against is staged empty, and an "
                f"empty rule is not a rule. Nothing was reviewed. Next step: run the review "
                f"again, which stages the body anew",
            )
        texts.append(text)
    return texts


def _require_answer_fits(wrapped: str) -> None:
    """Refuse an answer larger than one call may hand back (`REVIEW_REPLY_CAP_BYTES`).

    Weighed as Temporal will carry it (`review_answer_wire_bytes`): the answers of one wave
    come back in ONE result message with a 2 MiB ceiling, and an unbounded answer would cost
    the other calls of its wave theirs.
    """
    size = review_answer_wire_bytes(wrapped)
    if size <= REVIEW_REPLY_CAP_BYTES:
        return
    raise ReviewGroupError(
        f"the review answer is {size} bytes as Temporal carries it, over the "
        f"{REVIEW_REPLY_CAP_BYTES}-byte cap one call may hand back — the answers of a whole "
        f"wave share one result message, and this one would cost the others theirs. Nothing "
        f"from this call was kept, and its files are reviewed again on the next run. If it "
        f"repeats, the reviewer writes more than a call can carry: send fewer files per call "
        f"(REVIEW_UNITS_PER_SIGHTED_CALL), or raise REVIEW_REPLY_CAP_BYTES together with the "
        f"result ceiling it must stay under",
    )


def _material_root(job: ReviewGroupInput) -> Path | None:
    """The review clone this group's DIFF is read from, or ``None`` when it has none.

    It is NOT where the reviewer stands. That is `_checkout`, a plain tree of the
    reviewed commit; this root is a git repository holding `.git` and nothing else
    (ADR-130), so it has one reader — the material read, which asks git for the
    range here. Reading the diff in one directory while standing in another is not
    a split view: both are the same repository at the same commits, one as history
    and one as files. What WOULD split them is two resolutions of this path, which
    is why it is resolved once and carried.

    The path is COMPOSED from the area and the job's segments, never accepted as a
    directory — the same move `ensure_material` makes one service over, and for the
    same reason: with no parameter for a path there is nothing a caller can point at
    the analysis clone. ``contain`` then catches the segments themselves walking out
    with ``..``, which is the half composition alone does not cover.

    **A missing root is a FAILURE, never a quiet fall back to blind.** Both answers
    produce a reply and one of them is a review of hunks reported as a review of a
    change. The whole point of bumping the contract was to make that inexpressible;
    re-introducing it here as an ``except`` would put it back one layer down.
    """
    if not job.material_segments:
        return None

    area = StagingArea(Path(settings.clones_dir), REVIEW_MATERIAL_AREA)
    root = area.path(*job.material_segments)
    if area.contain(root) is None:
        msg = (
            f"the review material segments {job.material_segments!r} resolve outside "
            f"{area.root} — refusing to run a reviewer there"
        )
        raise ReviewGroupError(msg)
    if not root.is_dir():
        msg = (
            f"the review material root {root} does not exist on this worker. The "
            f"stack composes it under its own /clones and this host reads the SAME "
            f"bind mount at {settings.clones_dir}; a mismatch there is the usual "
            f"cause. Nothing was reviewed"
        )
        raise ReviewGroupError(msg)
    return root


def _checkout(job: ReviewGroupInput) -> Path | None:
    """The tree the reviewer stands in, or ``None`` when the group is blind.

    Composed and contained like `_material_root`, and for the same reasons — plus one
    check that root does not need: the address must name ONE run's tree
    (`CHECKOUT_DEPTH` segments). A shorter one is the directory of every run's tree of
    the repository, a longer one is inside a tree; both are real directories inside the
    area, so containment alone would let a reviewer stand there. Each refusal names its
    own cause — they once shared a sentence about containment, which sends a reader to
    the bind mount when the segment count is what refused the run.

    It is NOT the material root: that one is a git repository holding `.git` and
    nothing else, which is where every sighted pass stood until 2026-09-22 — so a
    missing tree is a REFUSAL, never a fall-back to the root. The fall-back is the
    empty directory this field exists to end.
    """
    if not job.material_segments:
        return None
    if not job.checkout_segments:
        msg = (
            "this group was dispatched to review in a checkout but names no tree to "
            "stand in — the orchestrator that dispatched it predates the reviewer's "
            "checkout, and standing in the review clone instead would review from an "
            "empty directory. Nothing was reviewed"
        )
        raise ReviewGroupError(msg)

    area = StagingArea(Path(settings.clones_dir), REVIEW_CHECKOUT_AREA)
    tree = area.path(*job.checkout_segments)
    if area.contain(tree) is None:
        msg = (
            f"the reviewer's checkout segments {job.checkout_segments!r} resolve outside "
            f"{area.root} — refusing to run a reviewer there"
        )
        raise ReviewGroupError(msg)
    if len(job.checkout_segments) != CHECKOUT_DEPTH:
        msg = (
            f"the reviewer's checkout address {job.checkout_segments!r} has "
            f"{len(job.checkout_segments)} segment(s); one run's tree is addressed by "
            f"exactly {CHECKOUT_DEPTH} (<project>/<repo>/<run>), and any other depth "
            f"names a directory shared with other runs or a part of a tree. Nothing was "
            f"reviewed"
        )
        raise ReviewGroupError(msg)
    if not tree.is_dir():
        msg = (
            f"the reviewer's checkout {tree} does not exist on this worker. The "
            f"orchestrator writes it under its own /clones and this host reads the SAME "
            f"bind mount at {settings.clones_dir}; a tree that is gone was reclaimed "
            f"after its run's hold ended. Nothing was reviewed"
        )
        raise ReviewGroupError(msg)
    return tree


def _posture(checkout: Path | None) -> _Posture:
    """Where the reviewer stands, from the tree that was already resolved."""
    if checkout is None:
        return _Posture(cwd=tempfile.mkdtemp(prefix="review-group-"))
    return _Posture(
        cwd=str(checkout), allowed_tools=REVIEW_ALLOWED_TOOLS, disposable=False,
    )


def _require_language(job: ReviewGroupInput) -> None:
    """The language this group is written in — the one its verdicts are signed with.

    Refused when it is not one `REVIEW_LANGUAGES` offers, and never read as English:
    review-service signs every verdict with the instruction for the language it put on
    the group, so a worker that fell back to English would store an English review under
    the signature of another language. A group with no language can only come from a
    review-service older than the contract that carries it (ADR-165).
    """
    if job.language not in REVIEW_LANGUAGES:
        msg = (
            f"this review group names no language this worker can write in "
            f"({job.language!r}); the review-service that dispatched it signs its verdicts "
            f"with an instruction this worker would not send. Nothing was reviewed"
        )
        raise ReviewGroupError(msg)


def _require_model(job: ReviewGroupInput) -> str:
    """The model this group is judged by — the one its verdicts are signed with.

    Refused when absent, never defaulted to this worker's own `claude_model`: that
    default is what judged every review before 2026-09-22 with a model the signature
    did not name (asked for Opus 5, run as this worker's default). A
    job with no model can only come from a review-service older than the contract that
    carries it, and a loud refusal there is the whole point of the version.
    """
    model = job.model.strip()
    if not model:
        msg = (
            "this review group names no model, so its verdicts could not be signed by "
            "the reviewer that produced them — the review-service that dispatched it "
            "predates the model travelling with the group. Nothing was reviewed"
        )
        raise ReviewGroupError(msg)
    return model


async def _read_material(job: ReviewGroupInput, root: Path | None) -> str:
    """The diff this group is judged on — the one place that decides it.

    Three roads reach this activity and the job's own fields say which:

    * **the units CARRY hunks** — a caller handed over a diff (`ReviewSuppliedDiff`
      with no tree, `RunReview` with one). Judged untouched. Recomputing here would
      quietly review the whole of ``base..head`` instead of what was asked about,
      and the caller would never learn its question had been replaced.
    * **a checkout and two ends, hunks empty** — the branch road, where Council
      MEASURES the change. The lines never travel: `review_service.servicer` builds
      its units from the measured file list, and the hunks of five hundred files
      would be a payload nobody can send. So they are read HERE, out of the tree the
      agent is already standing in.
    * **no checkout and no hunks** — nothing arrived and there is nowhere to look.
      Returned empty, and the prompt says so; the upstream waiver is what keeps a
      group like this from being built in the first place.

    **The read is the SAME read the placement makes.** `measure_review_hunks` calls
    `diff_hunks` over this directory — one tree under two names across a bind mount
    — at these two commits and renders it through this same `render_material`. That
    is the one-material invariant `review_service.domain.run._diff_text` states: the
    text the model quotes from and the structure the anchor matches against must be
    the same hunks, or every finding comes back unplaceable with no way to say why.
    Passing a different context width, dropping ``files``, or rendering the lines
    some other way here breaks it silently.

    **Every way the material is unobtainable RAISES**, with the range in the
    message. This is not a second waiver — `review_service.domain.run` owns the
    question of which units deserve no review, and one module deciding "there is
    nothing to review here" is the whole reason that question has a single home.
    This is a failure with a cause: the group was ordered reviewed and could not be
    read. The alternative is an empty prompt whose ``{"findings": []}`` stores as a
    clean review of material nobody was shown.

    **What it does not do:** it cannot tell a range git refused from one the worker
    lacks the objects for — both arrive as an unreadable reason and are reported as
    one. The reason text is git's own, which is what makes the two separable by a
    reader even though this function does not separate them.
    """
    supplied = "\n\n".join(
        f"--- {u.path} ---\n{u.hunks}" for u in job.units if u.hunks.strip()
    )
    if supplied:
        return supplied
    if root is None:
        return ""
    if not job.base_sha or not job.head_sha:
        msg = (
            f"the group under {job.anchor or '(the repository root)'} stands in a "
            f"checkout but names no base or no head, so there is no range to read. "
            f"Judging the working copy would review whatever happens to be on disk. "
            f"Nothing was reviewed"
        )
        raise ReviewGroupError(msg)

    # BOTH ends of a rename, because `-M` matches by comparing the two sides: a
    # pathspec carrying only the new path leaves the old one outside what git may
    # look at, the rename comes back as a fresh ADDITION, and the reviewer raises
    # findings against every line of a file nobody touched — each of which anchors.
    read = await diff_hunks(
        root,
        base=job.base_sha,
        head=job.head_sha,
        files=[
            ChangedFile(
                operation=u.operation, path=u.path, previous_path=u.previous_path,
            )
            for u in job.units
        ],
    )
    if read.unreadable_reason:
        msg = (
            f"the material of {job.base_sha}..{job.head_sha} could not be read in "
            f"{root}: {read.unreadable_reason}. Nothing was reviewed"
        )
        raise ReviewGroupError(msg)
    rendered = "\n\n".join(
        f"--- {path} ---\n{render_material(hunks)}"
        for path, hunks in read.by_path().items()
    )
    if not rendered:
        msg = (
            f"git answered for {job.base_sha}..{job.head_sha} in {root} with no "
            f"readable lines — a binary blob or a change that moved none (a pure "
            f"rename, a chmod). Such a unit is waived upstream, so a group carrying "
            f"one is a defect in the plan. Nothing was reviewed"
        )
        raise ReviewGroupError(msg)
    return rendered



@register_host_activity
@activity.defn(name="run_review_group")
async def run_review_group(job: ReviewGroupInput) -> str:
    """Review one group and return its answer object as JSON text, in the v9 envelope.

    The envelope (`wrap_review_answer`, ADR-166) carries the reply VERBATIM beside the
    models the CLI's endpoint said answered it — on an installation with its own gateway
    not necessarily the model the verdicts are signed with, and review-service is the one
    that can put the two side by side.

    The object the CLI validated, re-serialised — its findings unread here:
    `review_service.domain.reply` reads them per item and `review_service.domain.turn`
    records the units, and a second reader of the findings here would give one answer
    two readers that drift. What this activity does judge before handing the answer on
    — the refusal words and the per-file verdicts — is in the module docstring.

    The posture — checkout and tools, or throwaway and neither — comes from the job's
    own fields; see the module docstring for why it may not come from anywhere else.

    The ORDER is half the property. The material is read out of the checkout before
    a model is spent, so a group whose diff cannot be obtained fails with the range
    in its message instead of buying a verdict about an empty prompt. That is why
    the prompt can no longer be composed first: on the branch road its Diff section
    does not exist until the tree has been asked.
    """
    require_contract(job.contract_version, activity="run_review_group")
    _require_units(job)
    model = _require_model(job)
    _require_language(job)
    # The rules it names, read before anything else is spent: a group missing one of its
    # rules is refused rather than judged against the rest (ADR-169). The resolved group is
    # exactly the group that carried them inline, so ONE builder composes the prompt.
    job = dataclasses.replace(job, rules=[*job.rules, *_named_rules(job)], rule_refs=[])
    root = _material_root(job)
    checkout = _checkout(job)
    material = await _read_material(job, root)
    prompt = build_review_prompt(job, material=material)
    posture = _posture(checkout)
    mcp_config_path = (
        write_mcp_config(job.mcp_token, prefix="review-mcp-")
        if job.mcp_token and posture.allowed_tools
        else ""
    )
    # The prompt SIZE is logged beside the rule count because the two answer
    # different questions and only the second is currently bounded by anything.
    # A reply that carries no JSON object is diagnosable only if the operator can
    # see how much text the model was handed: this project's own rulebook reached
    # 208 850 characters across 76 enabled conventions on 2026-09-10, and the
    # review path has no budget for that volume at all. Without this number the
    # failure reads as "the model misbehaved" — a statement about the model rather
    # than about what we sent it.
    logger.info(
        "run_review_group: %d unit(s) under %r, %d rule(s), %d prompt chars, model %s, %s",
        len(job.units), job.anchor, len(job.rules), len(prompt), model,
        "in a checkout with the graph" if mcp_config_path
        else "in a checkout" if posture.allowed_tools
        else "on the prompt alone",
    )
    # The files THIS call was given: every one must carry a verdict in the answer.
    seen = _RejectedReply(functools.partial(
        validate_review_reply, paths=[unit.path for unit in job.units],
    ))
    # Who answered, in the endpoint's words — every attempt, because a correction is
    # shown the answer it corrects.
    answered_by: list[str] = []
    try:
        outcome = await agent_runner.run_agent(
            claude_binary=settings.claude_binary,
            # The model the verdicts are SIGNED with, not this worker's own default —
            # see `_require_model` for what the default cost.
            model=model,
            cwd=posture.cwd,
            prompt=prompt,
            # The budget covers the whole call INCLUDING the correction, so a retry
            # cannot push this past the workflow's start_to_close, which derives
            # from the same number.
            timeout_seconds=REVIEW_TIMEOUT_SECONDS,
            validate=seen,
            # A full re-ask is safe here and only here: this job writes NOTHING, so
            # a second pass cannot duplicate anything. The batch jobs hold
            # knowledge-write tools and must restate instead.
            correct=agent_runner.REGENERATE,
            mcp_config_path=mcp_config_path,
            allowed_tools=posture.allowed_tools,
            # The answer as a validated OBJECT — see `validate_review_reply`.
            json_schema=json.dumps(review_output_schema()),
            # A run's groups are judged in parallel; the worker's cost line names its
            # group so a duration can be tied back to the units it measured.
            label=f"{len(job.units)} unit(s) under {job.anchor!r}",
            answered_by_out=answered_by,
        )
        if outcome.problem:
            # The size travels INTO the failure, not only into the log. The record
            # a person reads is the run's `coverage.reasons`, and an operator
            # holding "the reply carries no JSON object" has nothing to act on;
            # the same sentence with the prompt's size points at the one input we
            # control. Carrying the cause into the user-visible record is the rule
            # this obeys — the log line above is not a substitute for it.
            raise ReviewGroupError(
                f"{outcome.problem} "
                f"(the prompt carried {len(prompt)} characters and "
                f"{len(job.rules)} rules; {seen.excerpt()})",
            )
        if outcome.corrected:
            # The rejected first reply travels HERE and nowhere else on a run
            # that succeeded. A rescued run has no failure, so `coverage.reasons`
            # — a field of CAUSES — would be the wrong address for it: an entry
            # there would tell a person something went wrong when nothing did.
            #
            # This is the pair the failure branch cannot produce: one model, one
            # input, a bad answer and a good one an attempt apart. Discarding it
            # left the instrument waiting for a run where BOTH attempts fail,
            # which live measurement puts at roughly two runs in three — a bet
            # rather than a plan. Raised by the peer session `ai-council-2d`.
            logger.info(
                "run_review_group: the retry earned its cost (%s)", seen.excerpt(),
            )
        reply = str(outcome.value)
        # Length, not a finding count. Counting here would put a SECOND reader of
        # the model's answer in the module whose docstring promises there is only
        # one — and it would have lied: `outcome.value` is already-collected text,
        # and `find_summary` re-collects, which yields nothing. The same
        # non-idempotence that the validator above documents, one line later.
        logger.info(
            "run_review_group: reply of %d chars, answered by %s",
            len(reply), ", ".join(answered_by) or "a model the endpoint did not name",
        )
        wrapped = wrap_review_answer(reply, answered_by, rules_read=len(job.rules))
        _require_answer_fits(wrapped)
        return wrapped
    finally:
        # ONLY what this run created. The reviewer's checkout is a StagingArea path
        # the orchestrator wrote for the whole RUN and reclaims when the run's hold
        # ends — deleting it here would pull the tree out from under the next group of
        # the same wave, which stands in the same one.
        if posture.disposable:
            shutil.rmtree(posture.cwd, ignore_errors=True)
        if mcp_config_path:
            with contextlib.suppress(OSError):
                os.unlink(mcp_config_path)



__all__ = [
    "FINDINGS_KEY",
    "REVIEW_TIMEOUT_SECONDS",
    "ReviewGroupError",
    "build_review_prompt",
    "run_review_group",
    "validate_review_reply",
    "where_the_reviewer_stands",
]
