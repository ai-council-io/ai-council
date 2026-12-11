"""The ``run_knowledge_review`` Temporal activity (ADR-195, KC-2.4, KC-2.19).

## What it does not do

- It changes nothing in Council and applies nothing. The reviewer reads — its token is the
  project owner's narrowed by the signed ``read_only`` claim, so the gateway refuses it every
  write (R-KR-40) — and what it answers goes back to the orchestrator, which stores each verdict
  on its request; the applier turns it into marks.
- It does not judge a verdict's substance — only its form (`knowledge_review.read_answer`) and
  whether its grounds are in their sources word for word (R-KR-16). A second opinion is the
  orchestrator's to ask.
- It does not review an entry bigger than `knowledge_review.ENTRY_MAX_CHARS`, nor a task whose
  texts it cannot read: those are named per task and cost no model.
- The checkout, the bodies and the diffs are the orchestrator's. A missing tree or material
  directory fails the run with the place named; it is never replaced by an empty directory, which
  is how a sighted reviewer once reviewed nothing and reported a clean review (ADR-130).

## What it does

TWO tiers over a few TASKS of ONE line (KC-2.19, R-KR-50, KR-8), in this one activity, so the
workflow's command sequence is unchanged. Each task is asked of the tier its KIND names
(`knowledge_review.tier_of`, KR-65), in this order:

1. **The short call** (`TIER_SHORT`) — one ``claude -p`` with NO tools and no MCP servers, over the
   run's PAIR tasks and their two texts. It answers, says it could not review, or says the texts do
   not settle the task (`OUTCOME_ESCALATE`), which closes the pair `could_not_review` with its reason:
   two texts are all there is to read, and no tier comes after it for a pair.
2. **The agent** (`TIER_AGENT`) — standing in the line's checkout with the read-only tools of
   `KNOWLEDGE_REVIEW_ALLOWED_TOOLS`, asked about every CODE task of the run, in their order, in one
   call. It reads the code itself; nothing comes after it either.

Why code tasks skip the short call: on the same 40 runs, the agent alone cost $0.0586 a code task
against $0.0865 for the short call with escalation (R = 0.678 [0.630; 0.728]), and was not dearer even
where the short call settled everything — the bodies the short call had to be handed cost more than
the agent reading what it needs (KR-60, `knowledge/note/ccce98955cc34b3384e3dddf2731af66`).

Each tier's answer is an object held to `knowledge_review_output_schema` for its own tier (ADR-138)
and is read task by task: a task left without an accepted verdict costs one correction (the same
full re-ask, `REGENERATE` — the reviewer writes nothing, so a second pass repeats no side effect),
and after it the run answers for every task anyway — an accepted verdict, the reviewer's own "could
not" with its reason, a refusal named (R-KR-41), or a failure with its cause. Every verdict says
which tier produced it (`KnowledgeReviewVerdict.tier`), so the run that paid for an answer can be
told from the run that did not.

Every ground of an accepted verdict is looked up in its source — the task's diff, its entry, the
other entry of a pair, a file of this run's checkout, or a related entry read through the gateway
with the job's own read-only token — by the one rule `knowledge_review.ground_found` (R-KR-16). A
verdict whose ground is not there is not accepted, exactly like one that rests on no ground (a pair
answered `alongside` may: it marks nothing, KR-58): the correction names the unfound quotes, and a
task still ungrounded after it fails with them named, so the queue asks again later. It carries no
answer to its request, so nothing can apply it. A source that could not be read — the gateway down
for a moment — fails the task the same way, and the queue's retry is what heals it.

Every MCP call that answered with an error is reported (``observed``), and so is every search the
reviewer says came back empty where it then found the data (R-KR-12) — both travel back for the
orchestrator to record as tool defects.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from ai_council_shared import knowledge_review as _shared_review
from ai_council_shared.agent_budgets import (
    KNOWLEDGE_REVIEW_BUDGET_SECONDS,
    KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS,
)
from ai_council_shared.agent_job_contract import (
    FAILED_BY_INSTRUMENT,
    FAILED_BY_REVIEWER,
    KNOWLEDGE_REVIEW_ANSWERED,
    KNOWLEDGE_REVIEW_COULD_NOT_REVIEW,
    KNOWLEDGE_REVIEW_FAILED,
    KNOWLEDGE_REVIEW_REFUSED,
    KNOWLEDGE_REVIEW_TASK_PAIR,
    TIER_AGENT,
    TIER_SHORT,
    KnowledgeReviewInput,
    KnowledgeReviewItem,
    KnowledgeReviewOutcome,
    KnowledgeReviewToolFailure,
    KnowledgeReviewVerdict,
)
from ai_council_shared.code_identity import code_identity, source_snapshot
from ai_council_shared.knowledge_review import (
    ANSWER_KEY,
    COULD_NOT_REVIEW,
    ENTRY_MAX_CHARS,
    KNOWLEDGE_REVIEW_ALLOWED_TOOLS,
    OUTCOME_ESCALATE,
    PLACED_SOURCES,
    SHORT_CALL_TOOLS,
    AnswerReading,
    GroundReader,
    GroundSource,
    TaskMaterial,
    UnfoundGround,
    code_ref_path,
    diff_place,
    ground_line,
    ground_place,
    knowledge_review_output_schema,
    knowledge_review_prompt,
    knowledge_review_prompt_identity,
    knowledge_review_short_prompt,
    oversized_reason,
    placed_grounds,
    read_answer,
    tier_of,
    unfound_grounds,
    ungrounded_failure_kind,
    ungrounded_problem,
    verdict_json,
    without_ungrounded,
)
from ai_council_shared.pattern_matching import PROJECT_FQN_SEPARATOR
from ai_council_shared.review_checkout import CHECKOUT_DEPTH
from ai_council_shared.staging import KNOWLEDGE_REVIEW_AREA, REVIEW_CHECKOUT_AREA, StagingArea
from temporalio import activity

from agent_job_worker import agent_runner
from agent_job_worker.config import settings
from agent_job_worker.contract import require_contract
from agent_job_worker.mcp_access import write_mcp_config
from agent_job_worker.registry import register_host_activity

if TYPE_CHECKING:
    from agent_job_worker.agent_runner import FailedToolCall, SchemaAnswer

logger = logging.getLogger(__name__)

#: Segments addressing one run's staged bodies: ``<project>/<run>``.
_MATERIAL_DEPTH = 2

#: The biggest checkout file a code ground is looked up in. Above it the ground is named unchecked
#: rather than read: a generated file of hundreds of megabytes is no place a verdict rests on.
_GROUND_FILE_MAX_BYTES: Final = 8 * 1024 * 1024

#: How long one read of a related entry may take. The gateway is local; a read slower than this is
#: a gateway in trouble, and the ground is named unchecked with its cause.
_GATEWAY_READ_TIMEOUT_S: Final = 15.0

#: The two clocks of one run, each the shared object rather than a number of this module's (KR-8).
#: Their SUM is the activity's ceiling, which the orchestrator derives from
#: `agent_budgets.KNOWLEDGE_REVIEW_RUN_SECONDS`;
#: `tests/unit/test_contracts/test_the_two_tiers_of_a_knowledge_review_share_one_ceiling.py` holds
#: the identity.
SHORT_CALL_SECONDS: Final = KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS
AGENT_TIER_SECONDS: Final = KNOWLEDGE_REVIEW_BUDGET_SECONDS


class KnowledgeReviewError(Exception):
    """The run cannot stand where it was sent; the message names the place."""


def _checkout(job: KnowledgeReviewInput) -> Path:
    """The tree this run's reviewer stands in — the orchestrator wrote it for this run."""
    area = StagingArea(Path(settings.clones_dir), REVIEW_CHECKOUT_AREA)
    if len(job.checkout_segments) != CHECKOUT_DEPTH:
        msg = (
            f"the checkout address {job.checkout_segments!r} has {len(job.checkout_segments)} "
            f"segment(s); one run's tree is addressed by exactly {CHECKOUT_DEPTH} "
            f"(<project>/<repo>/<run>). Nothing was reviewed"
        )
        raise KnowledgeReviewError(msg)
    tree = area.path(*job.checkout_segments)
    if area.contain(tree) is None:
        msg = f"the checkout segments {job.checkout_segments!r} resolve outside {area.root}"
        raise KnowledgeReviewError(msg)
    if not tree.is_dir():
        msg = (
            f"the checkout {tree} does not exist on this worker — the orchestrator writes it "
            f"under its /clones, which this host reads at {settings.clones_dir}. Nothing was "
            f"reviewed"
        )
        raise KnowledgeReviewError(msg)
    return tree


def _read_named(area: StagingArea, job: KnowledgeReviewInput, name: str, what: str) -> str:
    """One staged text of this run by name — raises `OSError` naming it when it cannot be read."""
    where = area.contain(area.path(*job.material_segments, name)) if name else None
    if where is None:
        msg = f"the {what} {name!r} is not in this run's material"
        raise OSError(msg)
    return where.read_text(encoding="utf-8")


def _material(
    job: KnowledgeReviewInput,
) -> tuple[dict[str, TaskMaterial], dict[str, str]]:
    """Each task's staged texts by request, and why for the tasks whose texts cannot be read.

    A code task without a staged diff is still a task — its ``evidence_note`` says why there is
    none, and the reviewer reads the changed symbols at the line's code instead.
    """
    area = StagingArea(Path(settings.clones_dir), KNOWLEDGE_REVIEW_AREA)
    material: dict[str, TaskMaterial] = {}
    unread: dict[str, str] = {}
    if len(job.material_segments) != _MATERIAL_DEPTH:
        reason = f"the material address {job.material_segments!r} is not <project>/<run>"
        return {}, {item.request_fqn: reason for item in job.items}
    for item in job.items:
        try:
            body = _read_named(area, job, item.body_ref, "body")
            other = (
                _read_named(area, job, item.other_body_ref, "other entry's body")
                if item.task == KNOWLEDGE_REVIEW_TASK_PAIR else ""
            )
            diff = _read_named(area, job, item.evidence_ref, "diff") if item.evidence_ref else ""
        except OSError as exc:
            unread[item.request_fqn] = f"the task's texts could not be read: {exc}"
            continue
        material[item.request_fqn] = TaskMaterial(body=body, other_body=other, diff=diff)
    return material, unread


@dataclass
class _Read:
    """What the last attempt answered — kept because a correction that still leaves an entry
    unanswered hands back no value, and the entries it DID answer must not be lost with it.

    ``unfound`` is that attempt's grounds not found in their sources, by request — the verdicts
    ``reading`` no longer holds for that reason; read with it, never with another attempt's."""

    answer: SchemaAnswer | None = None
    reading: AnswerReading | None = None
    unfound: dict[str, list[UnfoundGround]] = field(default_factory=dict)


#: This module and the shared review module as their files stood when this module was imported — the
#: code the process runs until it starts again. Read at each call instead, an edit of a file under a
#: running worker moved the identity of code that had not changed (KR-46).
_REVIEW_CODE_AS_LOADED = (source_snapshot(sys.modules[__name__]), source_snapshot(_shared_review))


def worker_identity() -> str:
    """The identity of the review code this worker loaded — this module and the shared review module it
    runs, as their files stood when the process imported them, whatever they hold now.

    A request this code failed for Council's own reason (`FAILED_BY_INSTRUMENT`) is asked again once
    the identity the queue last heard from a worker is another (`reopen_instrument_failures`).
    """
    return code_identity(*_REVIEW_CODE_AS_LOADED)


class _GroundSources:
    """Where a ground's words are looked up (R-KR-16), for one run.

    ``diff``, ``entry`` and ``other_entry`` are the task's own texts as this run staged them (an
    entry with its title). ``code`` depends on who answered: for the agent, a file of this run's
    checkout, never one outside it — it stands there and opens the files itself; for the SHORT CALL,
    nothing: it has no checkout and is handed no code (it answers pairs only, KR-65), so a line it
    quotes as code rests on nothing it was given. ``related_entry`` is read through the gateway with
    the job's own token, which reads and changes nothing (R-KR-40), once per entry per run: the
    correction asks about the same tasks.
    """

    def __init__(
        self, job: KnowledgeReviewInput, checkout: Path, material: Mapping[str, TaskMaterial],
    ) -> None:
        self._job = job
        self._checkout = checkout.resolve()
        self._material = material
        self._related: dict[str, GroundSource] = {}

    def for_task(self, item: KnowledgeReviewItem, tier: str = TIER_AGENT) -> GroundReader:
        """The reader of one task's grounds, as ``tier`` was able to read them."""
        texts = self._material.get(item.request_fqn)

        async def read(source: str, ref: str) -> GroundSource:
            if source in ("diff", "entry", "other_entry"):
                return self._own(item, texts, source)
            if source == "code":
                return self._code(ref) if tier == TIER_AGENT else self._not_shown(ref)
            if source == "related_entry":
                if ref not in self._related:
                    self._related[ref] = await asyncio.to_thread(self._entry, ref)
                return self._related[ref]
            return GroundSource(text=None, why=f"{source!r} is not a source a ground can name")

        return read

    @staticmethod
    def _own(item: KnowledgeReviewItem, texts: TaskMaterial | None, source: str) -> GroundSource:
        if texts is None:
            return GroundSource(text=None, why=f"the texts of task {item.request_fqn} were not read", ours=True)
        if source == "entry":
            return GroundSource(text=f"{item.entry_title}\n{texts.body}")
        if source == "other_entry" and item.task == KNOWLEDGE_REVIEW_TASK_PAIR:
            return GroundSource(text=f"{item.other_entry_title}\n{texts.other_body}")
        if source == "diff" and texts.diff:
            return GroundSource(text=texts.diff)
        return GroundSource(text=None, why=f"this task carries no {source.replace('_', ' ')}")

    @staticmethod
    def _not_shown(ref: str) -> GroundSource:
        """A code ground of a tier that was handed no code: nothing it was given holds the words."""
        path = code_ref_path(ref)
        if not path:
            return GroundSource(text=None, why="the code ground names no file")
        return GroundSource(text=None, why=f"no code of {path!r} was shown with this task")

    def place(self, item: KnowledgeReviewItem, tier: str, ground: Mapping[str, Any]) -> tuple[str, int] | None:
        """Where an accepted ``code`` or ``diff`` ground lies on the line's commit: the file, relative to
        the checkout, and the line its quote begins on (KR-13) — None for any other source, and for
        words on no line of that commit. A code ground is read in the checkout's file, which only the
        agent stands in; a diff ground in the task's diff.
        """
        source, quote = ground.get("source"), str(ground.get("quote") or "")
        texts = self._material.get(item.request_fqn)
        if source == "diff":
            return diff_place(quote, texts.diff) if texts is not None and texts.diff else None
        path = code_ref_path(str(ground.get("ref") or ""))
        if source != "code" or not path or tier != TIER_AGENT:
            return None
        text = self._code(path).text
        line = ground_line(quote, text) if text is not None else None
        return ((self._checkout / path).resolve().relative_to(self._checkout).as_posix(), line) if line else None

    def _code(self, ref: str) -> GroundSource:
        path = code_ref_path(ref)
        if not path:
            return GroundSource(text=None, why="the code ground names no file")
        file = (self._checkout / path).resolve()
        if not file.is_relative_to(self._checkout):
            return GroundSource(text=None, why=f"{path!r} is outside the checkout of this line")
        if not file.is_file():
            return GroundSource(text=None, why=f"{path!r} is not a file in the checkout of this line")
        size = file.stat().st_size
        if size > _GROUND_FILE_MAX_BYTES:
            # Our bound, not the reviewer's error: the file is there and may hold the words.
            return GroundSource(text=None, ours=True, why=(
                f"{path!r} is {size:,} bytes, more than the {_GROUND_FILE_MAX_BYTES:,} a ground is "
                f"looked up in"
            ))
        try:
            return GroundSource(text=file.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            return GroundSource(text=None, why=f"{path!r} could not be read: {exc}", ours=True)

    def _entry(self, ref: str) -> GroundSource:
        """A related record's title and text, through the gateway — blocking, so run in a thread.

        A rule is a record of the knowledge base too, and the reviewer reads rules with the same
        tools. Its address says so (``convention/<slug>``), so it is read where rules live and its
        name and text are what a quote is looked up in. Until 2026-10-14 every address went to the
        knowledge route, and a rule quoted word for word failed as "not in the entry".
        """
        fqn = ref.strip()
        if not fqn:
            return GroundSource(text=None, why="the related_entry ground names no entry")
        is_rule = fqn.rpartition(PROJECT_FQN_SEPARATOR)[2].startswith("convention/")
        record, route = ("rule", "conventions") if is_rule else ("entry", "knowledge")
        url = (
            f"{settings.gateway_url.rstrip('/')}/api/v1/projects/{self._job.project_id}"
            f"/{route}/{urllib.parse.quote(fqn, safe=':/')}"
        )
        request = urllib.request.Request(  # noqa: S310 — the fixed local gateway, not caller input
            url, headers={"Authorization": f"Bearer {self._job.mcp_token}"},
        )
        try:
            with urllib.request.urlopen(request, timeout=_GATEWAY_READ_TIMEOUT_S) as response:  # noqa: S310
                entry = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:  # noqa: PLR2004 — the one status that means "no such record"
                return GroundSource(text=None, why=f"no {record} {fqn!r} is readable on this line")
            return GroundSource(text=None, ours=True, why=(
                f"the {record} {fqn!r} could not be read: the gateway answered {exc.code}"
            ))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            logger.warning("knowledge review: reading %s for a ground failed: %s", fqn, exc)
            return GroundSource(text=None, why=f"the {record} {fqn!r} could not be read: {exc}", ours=True)
        if not isinstance(entry, dict):
            return GroundSource(text=None, why=f"the gateway answered no {record} for {fqn!r}", ours=True)
        if is_rule:
            return GroundSource(text=f"{entry.get('name') or ''}\n{entry.get('description') or ''}")
        return GroundSource(text=f"{entry.get('title') or ''}\n{entry.get('content') or ''}")


@dataclass
class _Verdicts:
    """One verdict per task, filled as each is decided."""

    by_request: dict[str, KnowledgeReviewVerdict] = field(default_factory=dict)

    def answered(self, item: KnowledgeReviewItem, tier: str, answer: str) -> None:
        """The task's verdict, answered by ``tier``."""
        self.by_request[item.request_fqn] = KnowledgeReviewVerdict(
            request_fqn=item.request_fqn, entry_fqn=item.entry_fqn, outcome=KNOWLEDGE_REVIEW_ANSWERED,
            answer_json=answer, tier=tier,
        )

    def closed(
        self, item: KnowledgeReviewItem, outcome: str, cause: str, *, failure_kind: str = "", tier: str = "",
    ) -> None:
        """The task closed with no verdict, and why — ``tier`` is "" when no tier was asked."""
        self.by_request[item.request_fqn] = KnowledgeReviewVerdict(
            request_fqn=item.request_fqn, entry_fqn=item.entry_fqn, outcome=outcome,
            cause=cause, failure_kind=failure_kind, tier=tier,
        )

    def in_order(self, job: KnowledgeReviewInput) -> list[KnowledgeReviewVerdict]:
        return [
            self.by_request[item.request_fqn] for item in job.items
            if item.request_fqn in self.by_request
        ]


def _tool_failures(
    observed: list[FailedToolCall], reading: AnswerReading | None,
) -> list[KnowledgeReviewToolFailure]:
    failures = [
        KnowledgeReviewToolFailure(tool=f.tool, query=f.arguments, why=f.error, observed=True)
        for f in observed
    ]
    if reading is not None:
        failures += [
            KnowledgeReviewToolFailure(
                tool=f["tool"], query=f["query"], why=f["why"], observed=False,
            )
            for f in reading.search_failures
        ]
    return failures


@dataclass
class _Tier:
    """One tier's call: what the model answered, and the reading of it."""

    tier: str
    result: agent_runner.CorrectedResult
    last: _Read

    @property
    def reading(self) -> AnswerReading | None:
        value = self.result.value
        return value if value is not None else self.last.reading


@dataclass
class _Run:
    """What both tiers of one run share: the job, its checkout and material, the ground sources —
    and what the run gathers across both calls (tools refused, models that answered, failed calls)."""

    job: KnowledgeReviewInput
    checkout: Path
    material: Mapping[str, TaskMaterial]
    sources: _GroundSources
    refused: list[str] = field(default_factory=list)
    answered_by: list[str] = field(default_factory=list)
    failed_calls: list[FailedToolCall] = field(default_factory=list)


def _validator(
    run: _Run, tier: str, asked: list[KnowledgeReviewItem], last: _Read,
) -> Callable[[str], Awaitable[tuple[Any, str | None]]]:
    """The check one tier's answer passes before it is accepted: the schema, then every ground found
    in its source (R-KR-16); ``last`` keeps what the latest attempt answered."""
    by_request = {item.request_fqn: item for item in asked}

    async def validate(stdout: str) -> tuple[Any, str | None]:
        answer = agent_runner.schema_answer(stdout, array_key=ANSWER_KEY)
        last.answer = answer
        last.unfound = {}
        if answer.problem:
            last.reading = None
            return None, answer.problem
        reading = read_answer(answer.value, asked, tier)
        for request_fqn, verdict in reading.verdicts.items():
            # An escalated task rests on nothing by construction: it is the short call saying the
            # material does not settle it, and the agent tier is what checks the grounds then.
            if verdict.get("outcome") in (COULD_NOT_REVIEW, OUTCOME_ESCALATE):
                continue
            missing = await unfound_grounds(verdict, run.sources.for_task(by_request[request_fqn], tier))
            if missing:
                last.unfound[request_fqn] = missing
        reading = _placed(run, tier, by_request, without_ungrounded(reading, last.unfound))
        last.reading = reading
        return reading, reading.problem

    return validate


def _placed(
    run: _Run, tier: str, asked: Mapping[str, KnowledgeReviewItem], reading: AnswerReading,
) -> AnswerReading:
    """``reading`` with each accepted verdict's ``code`` and ``diff`` grounds marked with where they lie
    (KR-13) — after the grounds check, so only a quote found in its source is placed. A task the tier
    escalated or could not review answers nothing, and its grounds are left as written."""
    return replace(reading, verdicts={
        fqn: verdict if verdict.get("outcome") in (COULD_NOT_REVIEW, OUTCOME_ESCALATE)
        else placed_grounds(verdict, lambda ground, item=asked[fqn]: run.sources.place(item, tier, ground))
        for fqn, verdict in reading.verdicts.items()
    })


def _lined(verdicts: list[KnowledgeReviewVerdict]) -> str:
    """How many code and diff grounds of the answered verdicts carry the place they lie — "N of M"."""
    grounds = [
        g for v in verdicts if v.answer_json for g in json.loads(v.answer_json).get("grounds") or []
        if isinstance(g, dict) and g.get("source") in PLACED_SOURCES
    ]
    return f"{sum(1 for g in grounds if ground_place(g))} of {len(grounds)}"


async def _ask_tier(run: _Run, tier: str, asked: list[KnowledgeReviewItem], mcp_config_path: str) -> _Tier:
    """Ask ONE tier about ``asked`` and read its answer (KR-8).

    The two tiers differ in the prompt, the tool surface, the schema and the clock. The question,
    the grounds rule (R-KR-16) and the one correction are the same, so they live here once. Tasks
    are numbered from 1 over ``asked``: the agent tier's prompt numbers the subset it is given.
    """
    mine = {item.request_fqn: run.material[item.request_fqn] for item in asked}
    short = tier == TIER_SHORT
    last = _Read()
    result = await agent_runner.run_agent(
        claude_binary=settings.claude_binary,
        model=run.job.model or settings.claude_model,
        cwd=str(run.checkout),
        prompt=knowledge_review_short_prompt(run.job, mine) if short else knowledge_review_prompt(run.job, mine),
        timeout_seconds=SHORT_CALL_SECONDS if short else AGENT_TIER_SECONDS,
        validate=_validator(run, tier, asked, last),
        correct=agent_runner.REGENERATE,
        mcp_config_path=mcp_config_path,
        allowed_tools=SHORT_CALL_TOOLS if short else KNOWLEDGE_REVIEW_ALLOWED_TOOLS,
        json_schema=_SHORT_SCHEMA if short else _SCHEMA,
        refusals_out=run.refused,
        answered_by_out=run.answered_by,
        failed_calls_out=run.failed_calls,
        label=f"{tier}: {len(asked)} task{'' if len(asked) == 1 else 's'} on {run.job.branch}",
    )
    return _Tier(tier=tier, result=result, last=last)


def _place(verdicts: _Verdicts, asked: list[KnowledgeReviewItem], pass_: _Tier) -> None:
    """Write a verdict for every task this tier was asked: what it answered, or why it did not.

    No tier comes after either one (KR-65): the short call is asked only about pairs, which two
    texts settle or nothing does, and the agent about code tasks, with nothing past it.
    """
    for item in asked:
        verdict = pass_.reading.verdicts.get(item.request_fqn) if pass_.reading is not None else None
        if verdict is not None:
            _place_verdict(verdicts, item, verdict, pass_.tier)
        else:
            _place_unanswered(verdicts, item, pass_)


def _place_verdict(
    verdicts: _Verdicts, item: KnowledgeReviewItem, verdict: Mapping[str, Any], tier: str,
) -> None:
    """Write what ``tier`` answered on ``item``."""
    outcome = verdict.get("outcome")
    if outcome == OUTCOME_ESCALATE:
        # Only the short call may say it (its schema has it), about the pairs it is asked; a pair's two
        # texts are all there is to read, so nobody else could settle it.
        why = f"the short call could not settle it: {verdict.get('reason') or 'no reason given'}"
        verdicts.closed(item, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, why, tier=tier)
    elif outcome == COULD_NOT_REVIEW:
        # The reviewer's own "could not" (its code is not in this checkout, the entry is not a claim).
        verdicts.closed(item, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, str(verdict.get("reason") or ""), tier=tier)
    else:
        verdicts.answered(item, tier, verdict_json(verdict, item))


def _place_unanswered(verdicts: _Verdicts, item: KnowledgeReviewItem, pass_: _Tier) -> None:
    """Close a task the last tier asked gave no accepted verdict for, with the cause a person reads:
    the reviewer refused, gave nothing usable, or its verdict did not stand after one correction."""
    reading, result, last = pass_.reading, pass_.result, pass_.last
    if reading is None:
        refusal = last.answer is not None and last.answer.refused
        cause = (
            f"the reviewer refused instead of answering: {result.problem}" if refusal
            else f"the reviewer gave no usable answer: {result.problem or 'no reason given'}"
        )
        verdicts.closed(
            item, KNOWLEDGE_REVIEW_REFUSED if refusal else KNOWLEDGE_REVIEW_FAILED, cause,
            failure_kind="" if refusal else FAILED_BY_REVIEWER, tier=pass_.tier,
        )
        return
    unfound = last.unfound.get(item.request_fqn)
    why = ungrounded_problem(unfound) if unfound else reading.problem or result.problem or "it was left out"
    verdicts.closed(item, KNOWLEDGE_REVIEW_FAILED, (
        f"the reviewer gave no accepted verdict for the {item.task} task on "
        f"{item.entry_fqn} after one correction: {why}"
    ), failure_kind=ungrounded_failure_kind(unfound) if unfound else FAILED_BY_REVIEWER, tier=pass_.tier)


def _corrected(passes: list[_Tier]) -> bool | None:
    """Whether any tier of the run had to correct an answer — None when none could say."""
    said = [p.result.corrected for p in passes if p.result.corrected is not None]
    return any(said) if said else None


#: The order the tiers are asked in within one run (KR-8): the short call, then the agent.
_TIERS: Final = (TIER_SHORT, TIER_AGENT)


async def _ask_and_place(run: _Run, verdicts: _Verdicts, tier: str, asked: list[KnowledgeReviewItem]) -> _Tier:
    """Ask ``tier`` about ``asked`` and write a verdict for each — the agent with an MCP config that
    lives as long as its call. The short call carries none at all: `build_agent_argv`'s one-shot
    posture has no servers, so writing the bearer to a file it cannot use would be a token on disk for
    nothing."""
    if tier != TIER_AGENT:
        pass_ = await _ask_tier(run, tier, asked, "")
    else:
        config = write_mcp_config(run.job.mcp_token, prefix="knowledge-review-mcp-")
        try:
            pass_ = await _ask_tier(run, tier, asked, config)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(config)
    _place(verdicts, asked, pass_)
    return pass_


def _log_run(
    run: _Run, verdicts: _Verdicts, by_tier: Mapping[str, list[KnowledgeReviewItem]], passes: list[_Tier],
) -> None:
    """One line per run: what each tier was asked and how every task ended."""
    job = run.job
    answered = sum(1 for v in verdicts.in_order(job) if v.outcome == KNOWLEDGE_REVIEW_ANSWERED)
    logger.info(
        "run_knowledge_review: %d task(s) on %s/%s — short call asked %d, agent asked %d, "
        "answered %d of %d; grounds lined %s; %s; %d failed on a ground not found; %d tool failure(s), "
        "refused tools %s", len(job.items), job.project_id, job.branch, len(by_tier[TIER_SHORT]),
        len(by_tier[TIER_AGENT]), answered, len(job.items), _lined(verdicts.in_order(job)),
        ", ".join(f"{v.outcome}/{v.tier or 'no tier'}" for v in verdicts.in_order(job)),
        sum(len(p.last.unfound) for p in passes), len(run.failed_calls), run.refused,
    )


@register_host_activity
@activity.defn(name="run_knowledge_review")
async def run_knowledge_review(job: KnowledgeReviewInput) -> KnowledgeReviewOutcome:
    """Answer the tasks of one line's run; a verdict for every one of them.

    Two tiers, one activity (KR-8), each asked about the tasks its kind names (`tier_of`, KR-65): the
    SHORT CALL about the pairs, then the agent about every code task. The workflow's command sequence
    is unchanged — one `run_knowledge_review` dispatch — so no replay is touched.
    """
    require_contract(job.contract_version, activity="run_knowledge_review")
    verdicts = _Verdicts()
    try:
        checkout = _checkout(job)
    except KnowledgeReviewError as exc:
        for item in job.items:
            verdicts.closed(item, KNOWLEDGE_REVIEW_FAILED, str(exc), failure_kind=FAILED_BY_INSTRUMENT)
        return KnowledgeReviewOutcome(
            verdicts=verdicts.in_order(job), problem=str(exc), worker_identity=worker_identity(),
        )
    if not job.mcp_token:
        cause = "no reviewer token was minted for this run; the reviewer cannot read Council"
        for item in job.items:
            verdicts.closed(item, KNOWLEDGE_REVIEW_FAILED, cause, failure_kind=FAILED_BY_INSTRUMENT)
        return KnowledgeReviewOutcome(
            verdicts=verdicts.in_order(job), problem=cause, worker_identity=worker_identity(),
        )

    material, unread = _material(job)
    for item in job.items:
        biggest = max(item.content_chars, item.other_content_chars)
        if item.request_fqn in unread:
            verdicts.closed(item, KNOWLEDGE_REVIEW_FAILED, unread[item.request_fqn], failure_kind=FAILED_BY_INSTRUMENT)
        elif biggest > ENTRY_MAX_CHARS:
            material.pop(item.request_fqn, None)
            verdicts.closed(item, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, oversized_reason(biggest))
    asked = [item for item in job.items if item.request_fqn in material]
    if not asked:
        return KnowledgeReviewOutcome(verdicts=verdicts.in_order(job), worker_identity=worker_identity())

    run = _Run(job, checkout, material, _GroundSources(job, checkout, material))
    by_tier = {tier: [item for item in asked if tier_of(item.task) == tier] for tier in _TIERS}
    passes = [await _ask_and_place(run, verdicts, tier, mine) for tier, mine in by_tier.items() if mine]
    _log_run(run, verdicts, by_tier, passes)
    return KnowledgeReviewOutcome(
        verdicts=verdicts.in_order(job),
        problem=passes[-1].result.problem or "",
        refused_tools=run.refused,
        tool_failures=_tool_failures(run.failed_calls, passes[-1].reading),
        answered_by=run.answered_by,
        prompt_identity=knowledge_review_prompt_identity(),
        worker_identity=worker_identity(),
        corrected=_corrected(passes),
        attempts=sum(p.result.attempts for p in passes),
    )


#: Serialised once per tier: the CLI takes the schema as an argument, and each is the same for every
#: run. The two differ in exactly what the tiers differ in (`knowledge_review_output_schema`).
_SCHEMA = json.dumps(knowledge_review_output_schema(TIER_AGENT))
_SHORT_SCHEMA = json.dumps(knowledge_review_output_schema(TIER_SHORT))
