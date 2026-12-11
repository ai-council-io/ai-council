"""What the orchestrator sends to the host agent-job worker, as objects rather than lists.

Same rule and same reason as ``analysis_contract`` — an activity scheduled BY NAME across a
task-queue boundary carries exactly one versioned object, because with a positional
``args=[...]`` the LENGTH of the list is the wire format and nobody declared it.

This queue is the more exposed of the two. ``analysis-worker`` at least ships with
``docker compose up``, so both halves move together on an ordinary deploy; the agent-job
worker runs **on the host**, outside the stack (``docs/agent-job-worker-deploy.md``), which
is the same situation that made the Windows scan box pay for this class twice before the
scan queue got a contract of its own.

One payload is not the same as one VERSIONED payload, and that difference cost two activities
(AF-254). The contradiction judge (removed with the curator, KC-2.21) sent a bare ``list[dict]``
and ``run_suggest_branch_name`` a bare ``str``: both are single arguments, so the arity gate passed
them justly, and neither carried a version. The reason the version matters is the same one written under
``_require_contract``: Temporal's JSON converter silently ignores unknown fields, so a host
worker one release behind drops a key added to those dicts tomorrow and answers the WRONG
question rather than failing. A version can only travel on an object, so both now send one.

## The version, and when to bump it

One number for the queue, not per activity — one worker process registers them all, so the
version is a property of the BUILD. Bump it when a worker built against an older version
could no longer do its job CORRECTLY: a new field it must honour, or a changed meaning for
an existing one. Adding a field with a default that older behaviour already matches does not
need a bump.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final, NamedTuple, Protocol

from ai_council_shared.severity import Severity
from ai_council_shared.temporal_wire import wire_bytes

#: Where the host worker polls. Declared once instead of spelled out per workflow.
AGENT_JOB_QUEUE = "ai-council-agent-jobs"

#: The ``ApplicationError.type`` a host job fails with when the Claude account the worker runs under
#: is at its limit (`claude_bridge.cli_limits`): the task did not run, nothing was answered and
#: nothing refused, and asking again before the limit lifts changes nothing. A caller that counts
#: attempts waits on it instead of spending one (`out_of_band.is_account_limit` in the orchestrator).
#: Its first detail is when the client said the limit lifts — ISO-8601 UTC, "" when it named no
#: reset (`account_limit_lifts`); its category is BENIGN, so the worker logs it without a traceback:
#: an account at its limit is a state of the account, not a failure of the worker.
ACCOUNT_LIMIT_ERROR_TYPE: Final = "AgentAccountLimit"


def account_limit_lifts(resets_at: int) -> str:
    """The first detail of an :data:`ACCOUNT_LIMIT_ERROR_TYPE` failure: epoch seconds as ISO-8601
    UTC, or "" for 0 — a client that named no reset. Text, so the Temporal UI shows a moment."""
    return datetime.fromtimestamp(resets_at, tz=UTC).isoformat() if resets_at > 0 else ""

#: The name the ticket-distillation job goes by — in the token minted for it (the signed `job`
#: claim, `ai_council_shared.auth`) and on the impediments page, whose rows from this job's
#: journal carry the same word. A report the job files is signed "ticket_distill job for
#: <owner>" instead of with the owner's bare id.
TICKET_DISTILL_JOB: Final = "ticket_distill"

#: The provenance an entry written by the ticket-distill job carries — the word graph-service's
#: provenance vocabulary uses for "a machine distilled this from a ticket" (AF-68). A ticket is the
#: history of how the system developed, not a description of how it is now, so knowledge review does
#: not check such an entry against the current code (R-KR-46, KC-D7).
TICKET_HISTORY_PROVENANCE: Final = "distill"


def provenance_source_for_job(job: str) -> str:
    """The provenance a write by ``job`` stamps on the entry it creates, or "" — nothing to claim.

    Read from the token's signed ``job`` claim, never from the body: the model writing an entry can
    neither opt in nor out of being ticket history, and a person's write is never filed as one. ""
    leaves graph-service to record the writer as a session, as it does for every other caller.
    """
    return TICKET_HISTORY_PROVENANCE if job == TICKET_DISTILL_JOB else ""


#: The knowledge reviewer's name (ADR-195, KC-2.4) — in its read-only token's signed `job` claim,
#: and on what the run reports about the tools that failed it.
KNOWLEDGE_REVIEW_JOB: Final = "knowledge_review"

#: What both sides speak.
#:
#: 1 — first structured payload; carries everything the positional lists did.
#: 2 — the judging and branch-name jobs send an object too, so every activity on this queue
#:     now carries a version (AF-254). A worker built against v1 cannot decode either payload,
#:     which makes THIS release one an older worker cannot serve — exactly the condition the
#:     bump rule below describes, so the two jobs it can still decode refuse with the sentence
#:     that names the remedy instead of failing on a shape it cannot read.
#: 3 — the review job stopped being blind. ``ReviewGroupInput`` carries ``material_segments``
#:     (the checkout the reviewer judges IN) and ``mcp_token`` (its owner-scoped graph access).
#:     A v2 worker decodes that payload FINE and silently ignores both, so it would judge the
#:     hunks alone and report the run as an ordinary success — a blind review byte-identical to
#:     a sighted one, which is exactly the condition the bump rule above names. The queue-wide
#:     refusal is the cost, and it is the cheaper half: the alternative is a review that looked
#:     at nothing and said so nowhere.
#: 4 — the hunks stopped travelling. On the road where Council MEASURES a change, the units
#:     arrive with empty ``hunks`` and the worker reads them itself out of the checkout it
#:     already stands in, from ``base_sha``/``head_sha``. A v3 worker decodes the payload fine,
#:     ignores both ends, finds nothing to render and sends the model a prompt whose diff reads
#:     "(the listed files carry no hunks)" — under an instruction demanding a quote copied
#:     verbatim from that diff. The likely reply is an empty findings array, which stores as a
#:     CLEAN REVIEW of material nobody was shown. Same condition, same cost, same trade.
#: 5 — the reviewer stands in a TREE and runs the model that signs it. ``ReviewGroupInput``
#:     carries ``checkout_segments`` (a plain checkout of the reviewed commit — until now the
#:     sighted cwd was the review clone, which holds `.git` and nothing else, measured on 5 of
#:     5 roots 2026-09-22) and ``model`` (the reviewer the verdicts are signed with — until now
#:     the worker ran its own ``claude_model``, so every stored verdict named
#:     Opus 5 — the constant every caller then sent — and was produced by the worker's
#:     own default).
#:     A v4 worker decodes the payload fine, drops both,
#:     reviews from an empty directory under a model nobody asked for, and reports an
#:     ordinary success: the condition the bump rule names, twice over.
#: 6 — the reviewer declares, per file, what it did with it (`REVIEW_EXAMINED_KEY`, ADR-142):
#:     `reviewed`, or `could_not_review` with a reason, and a file it leaves out earns a
#:     correction. Measured the day it was built: a reviewer with nothing it could judge
#:     answered `{"findings": []}` with not one word and was accepted as a clean review.
#:     A v5 worker decodes the payload fine, gives the model no way to say "I could not",
#:     and hands on an empty findings array that stores as a clean review of whatever it
#:     could not judge — the same condition, the same trade.
#: 7 — every finding carries a `title` the reviewer wrote (ADR-160): the schema demands it
#:     (`REVIEW_DEMANDED_FIELDS`) and the instruction says what it is. A v6 worker builds
#:     the OLD prompt and the OLD schema from its own import, while review-service signs
#:     every verdict with the NEW prompt (`reviewer_for`) — so it would review under one
#:     text and store the result under another's signature, and the stored findings would
#:     come back nameless. The refusal is louder and cheaper.
#: 8 — the review is written in the project's language (ADR-165): ``ReviewGroupInput``
#:     carries ``language`` and `review_instruction` folds it into the ONE text both sides
#:     read. A v7 worker decodes the payload fine, drops the language, and reviews in
#:     English under the signature of an instruction that asked for Russian — the verdict
#:     would be stored as the other language's answer. Same condition, same trade.
#: 9 — the answer names who ANSWERED (ADR-166): `run_review_group` hands back an envelope,
#:     the reply verbatim under `REVIEW_REPLY_KEY` and the models the CLI's endpoint named
#:     under `REVIEW_ANSWERED_BY_KEY` (`wrap_review_answer` / `unwrap_review_answer`). On
#:     an installation whose CLI talks to its own gateway, a gateway that maps the chosen
#:     id to another model otherwise writes every review under the chosen model's name.
#:     A v8 worker hands back the bare reply, which the reader refuses — the bump turns
#:     that into a refusal before a model is spent, instead of a check that silently never
#:     runs on the one installation it exists for.
#: 10 — a rule travels by NAME (ADR-169): ``ReviewGroupInput.rule_refs`` names each rule's body
#:     in the ``review-rules`` staging area (`staging.staged_rule_name`), where the orchestrator
#:     wrote it, and the body no longer rides the Temporal message — 12.9 MB of mostly rule
#:     bodies was refused at the gRPC frontend in production (2026-09-25). The worker reads the
#:     named bodies, reports how many reached the prompt (`REVIEW_RULES_READ_KEY`), and refuses
#:     an answer over `REVIEW_REPLY_CAP_BYTES`. A v9 worker decodes the payload fine, drops
#:     `rule_refs`, and judges against no rules while reporting an ordinary success — the
#:     condition the bump rule names.
#: 11 — a knowledge reviewer is given a TASK, not an entry (KC-2.19, R-KR-50): each
#:     ``KnowledgeReviewItem`` names its form (``task``) and its evidence — the diff of a code
#:     task (``evidence_ref``), the other entry of a pair (``other_body_ref``) — and the answer
#:     is one verdict per task in the new schema. A v10 worker decodes the payload fine, drops
#:     the task and the evidence, and asks the withdrawn open question ("is everything this
#:     entry says true?") over an entry with no position text; its answers fail the new reader,
#:     every request spends an attempt, and a model is paid for each. The refusal costs nothing
#:     and names the remedy.
#: 12 — the old base (KC-3.1, R-KR-07): a code task may come with NO diff — an entry nobody checked,
#:     asked against the code as it is — and the instruction says so (`KNOWLEDGE_REVIEW_INSTRUCTION`,
#:     the reason's words in `knowledge_review._REASON_WORDS`). A v11 worker decodes the payload
#:     fine and asks the task under an instruction that promises a diff of what changed, with the
#:     reason printed as a bare code — and its answers would be stored as reviews made under the
#:     instruction it never showed. Same condition, same trade.
#: 13 — the two tiers of one knowledge review (KR-8): `run_knowledge_review` asks a SHORT CALL first
#:     — one model with no tools over material the worker assembled — and hands the agent only the
#:     code tasks that call came back `escalate` on. A v12 worker decodes a v13 job fine and answers
#:     every task with the agent, at ~178 500 input tokens against ~27 000, which is the whole of
#:     what this version buys; and its verdicts carry no `tier`, so the run that paid for them
#:     cannot be told from the run that did not. Same condition as every bump above: the refusal
#:     costs nothing and names the remedy.
#: 14 — a finding names the rule it breaks (defect b23c7fb8): each staged rule is headed by its
#:     name (`review_rules.staged_rule_text`, under a new `staging.staged_rule_name`), and the
#:     reviewer's schema carries `rule`. A v13 worker decodes the job fine and runs the reviewer
#:     under a schema without `rule` — every finding would arrive unnamed while the run reads as
#:     one that could name them. Same condition, same trade.
#: 15 — a program's entry is reviewed by its status (ADR-236, decision 13): ``KnowledgeReviewItem``
#:     carries the status read off the entry's tags (``entry_program_status``), the prompt names it,
#:     and `knowledge_review.read_answer` refuses "no longer holds" on a plan. A v14 worker decodes
#:     the job fine, drops the status, and its "no" on a plan marks the plan outdated — the very
#:     answer this version exists to stop. Same condition, same trade.
AGENT_JOB_CONTRACT_VERSION = 15

#: The ``ApplicationError.type`` a worker refuses a job with when the job speaks a newer contract
#: than the worker (`agent_job_worker.contract.require_contract`). The orchestrator reads it as an
#: out-of-date worker (`out_of_band.is_out_of_date`): the job did not run, and nothing the job asked
#: about is to blame.
AGENT_JOB_CONTRACT_TOO_NEW: Final = "AgentJobContractTooNew"

#: Said to whoever reads the failure. This worker is installed on the host, so "rebuild the
#: container" would be the wrong sentence.
WORKER_UPDATE_HINT = (
    "update the host agent-job worker so both halves speak the same contract — see "
    "docs/agent-job-worker-deploy.md"
)


@dataclass
class DocumentIngestInput:
    """Input for ``run_document_ingest`` — one binding's changed documents."""

    project_id: str = ""
    source_id: str = ""
    #: Owner-scoped MCP session token, minted in-stack. The worker renders the agent's MCP
    #: config from it; empty means the agent gets no Council tools.
    mcp_token: str = ""
    docs: list[dict[str, Any]] = field(default_factory=list)
    contract_version: int = AGENT_JOB_CONTRACT_VERSION


@dataclass
class TicketDistillInput:
    """Input for ``run_ticket_distill`` — one binding's freshly-synced tickets.

    ``tickets`` are lightweight REFERENCES (``external_id`` + ``subject``); the agent reads
    each ticket in full itself.

    ``model`` is the project's ticket distillation model (KC-2.18), read by the sweep from the
    project's settings; "" — a sweep older than the setting, and the host worker's own model
    answers. An added field, not a contract change: a worker that predates it decodes the input
    without it, and a sweep that predates it sends none.
    """

    project_id: str = ""
    source_id: str = ""
    provider: str = ""
    mcp_token: str = ""
    tickets: list[dict[str, Any]] = field(default_factory=list)
    contract_version: int = AGENT_JOB_CONTRACT_VERSION
    model: str = ""


@dataclass
class BranchNameInput:
    """Input for ``run_suggest_branch_name`` — the task whose branch is being named.

    One field today, and that is the point: the job used to send ``task_title`` as a bare
    string, which is a single argument with nowhere to put a version. Pure generation — no
    tools, no MCP servers, no owner token — so there is nothing else to carry.
    """

    task_title: str = ""
    contract_version: int = AGENT_JOB_CONTRACT_VERSION


#: How a connection check ended (`run_claude_connection_check`, RN-1.0): a model wrote a message
#: through the address; it did not, with the words that ended the run; or the account the worker
#: runs under is at its limit — the address and the CLI are not at fault, and the check says so.
CONNECTION_CHECK_VERDICTS: Final = ("answered", "not_answered", "account_limit")


@dataclass
class ConnectionCheckInput:
    """Input for ``run_claude_connection_check`` — nothing to ask but the question itself.

    A dataclass rather than no argument at all so the job carries its contract version, the check
    every other job on this queue makes.
    """

    contract_version: int = AGENT_JOB_CONTRACT_VERSION


@dataclass
class ConnectionCheckResult:
    """What one connection check observed. Every field is what the run showed, nothing decided."""

    #: One of :data:`CONNECTION_CHECK_VERDICTS`.
    verdict: str = ""
    #: The words that ended a run no model answered; "" when one did.
    reason: str = ""
    #: The models the address said answered (`agent_runner.answering_models`).
    answered_by: list[str] = field(default_factory=list)
    #: ``ANTHROPIC_BASE_URL`` the CLI was given, without userinfo and query; "" — Anthropic itself.
    base_url: str = ""
    #: The first line ``claude --version`` printed; "" when it could not be read.
    cli_version: str = ""
    #: Why the version could not be read; "" when it was.
    cli_version_problem: str = ""
    #: How long the model call took, the version read excluded.
    seconds: float = 0.0


#: The key the review agent must put its findings under.
#:
#: Here rather than in either half, because BOTH halves must spell it identically
#: and neither owns it: the activity puts it in the prompt and validates the
#: reply against it, and review-service reads the array back out. Two literals
#: agree until one of them is edited, and the failure is silent — the reply is
#: well-formed, the reader finds nothing under the key it expects, and a group
#: reports as unreadable.
REVIEW_FINDINGS_KEY = "findings"

#: The field names ONE finding carries on the wire, keyed by the name the reader
#: gives that field internally.
#:
#: Both halves read this and neither spells a key: `run_review_group` GENERATES the
#: prompt's JSON example from it, and `review_service.domain.reply` reads items by
#: it. That is deliberate and it was bought — the first version had the prompt ask
#: for `file`/`quote` while the reader required `file_path`/`fragment`, so every
#: finding the model produced would have been dropped as "the item named no file"
#: and the run would have reported a clean review. Both sides' tests were green:
#: the activity never parses, and the reader's fixtures spelled its own names.
#:
#: The WIRE spelling is what the model sees, so it is short and unambiguous; the
#: internal one matches `anchoring` and `Place`, where a "fragment" is what gets
#: matched against the diff. The two are allowed to differ — they must not differ
#: by ACCIDENT.
REVIEW_FINDING_FIELDS: Final[Mapping[str, str]] = MappingProxyType({
    "title": "title",
    "file_path": "file",
    "fragment": "quote",
    "comment": "comment",
    "category": "category",
    "severity": "severity",
    "suggestion": "suggestion",
    "reasoning": "reasoning",
    # The NAME of the project rule the finding breaks, as the rule is headed in the prompt
    # (`review_rules.staged_rule_text`) — or empty when it rests on none. Read against the rules
    # the call was given (`review_service.domain.run`), never trusted as written: a name the call
    # was not given is dropped, not shown (defect b23c7fb8: the screen promised "checked against
    # your project's rules" while no finding could say which).
    "rule": "rule",
})

#: The wire keys an item MUST carry to be a finding at all. A missing one is a
#: dropped item with its own named cause, never a half-built finding.
REVIEW_REQUIRED_FIELDS: Final[tuple[str, ...]] = (
    REVIEW_FINDING_FIELDS["file_path"],
    REVIEW_FINDING_FIELDS["fragment"],
    REVIEW_FINDING_FIELDS["comment"],
    REVIEW_FINDING_FIELDS["severity"],
)

#: The wire keys the SCHEMA demands of the model — the required ones, plus the title.
#:
#: Two sets on purpose, and the difference is who pays for a missing field. The CLI
#: holds the model to this one (`review_output_schema`): a reply without a title is
#: refused and the model writes it again, which costs a turn. The reader holds an item
#: only to `REVIEW_REQUIRED_FIELDS`: dropping a finding because it came without a name
#: would cost the finding, and a problem without a name is still a problem — the screen
#: names such a one by its category.
REVIEW_DEMANDED_FIELDS: Final[tuple[str, ...]] = (
    REVIEW_FINDING_FIELDS["title"],
    *REVIEW_REQUIRED_FIELDS,
)


#: The key the reviewer declares under, per file it was given, what it did with it.
#:
#: The schema forces an OBJECT, and an object whose findings array is empty is the
#: strongest claim this system makes. Measured 2026-09-23 on the real worker path: a
#: reviewer given nothing it could judge (no diff, an empty working directory) answered
#: `{"findings": []}` with not one word — accepted, and it would have been stored as a
#: clean review. The old shape left a model no way to say "I could not"; this key gives
#: it one per file, and a file with NO verdict is a file nobody vouched for.
REVIEW_EXAMINED_KEY = "examined"

#: The envelope a review group's answer travels in from the host worker (contract v9,
#: ADR-166): the reply verbatim under this key — the model's run, byte for byte, which the
#: host worker never reshapes — ...
REVIEW_REPLY_KEY = "reply"

#: ... and under this one, the models the CLI's endpoint said ANSWERED — `message.model` of
#: the run's ``assistant`` events, the one place the gateway's word appears (`init.model`
#: and `result.modelUsage` only echo the request; measured on claude 2.1.281). Sorted and
#: distinct; EMPTY when the endpoint named no model, which a reader keeps apart from "the
#: chosen model answered".
REVIEW_ANSWERED_BY_KEY = "answered_by"

#: ... and under this one (contract v10, ADR-169), how many rule bodies reached the prompt —
#: carried inline and read by name together. The DOER's word: review-service compares it with
#: what it sent, because the rules a unit is signed with and the rules its model read must be
#: the same set, and only the worker knows the second.
REVIEW_RULES_READ_KEY = "rules_read"

#: The largest answer one review call may hand back, measured as Temporal carries it
#: (`review_answer_wire_bytes`). 96 KiB — twelve times the largest answer measured (7 976 B over
#: the stand's 40 retained `ReviewGroupsWorkflow` executions, 2026-09-26) — and sixteen of them,
#: one wave (`agent_budgets.REVIEW_CALLS_IN_FLIGHT`), stay under the 2 MiB result ceiling
#: (`limit.blobSize.error`). The workflow's RESULT is one message, and a bound on each answer is
#: the only thing that bounds it by construction: without one, a model that writes a long reply
#: loses the answers of the fifteen calls beside it.
REVIEW_REPLY_CAP_BYTES = 96 * 1024


#: The heaviest one review CALL may be on the way out, measured as Temporal carries it
#: (`review_call_wire_bytes`). The same 96 KiB as an answer and for the same reason: a dispatch
#: is one wave of calls (`agent_budgets.REVIEW_CALLS_IN_FLIGHT`), so sixteen of them stay under
#: the 2 MiB ``limit.blobSize.error`` whatever the change looks like. A call carries no rule
#: body since contract v10 and no hunk on the road where Council measures the change, so only
#: a caller's own diff can approach it — and `review_service.domain.run` cuts such a call by its
#: units, and refuses by name a single file whose diff alone is heavier.
REVIEW_CALL_CAP_BYTES = 96 * 1024


def review_call_wire_bytes(group: ReviewGroupInput) -> int:
    """How many bytes one call occupies in the dispatch Temporal carries (`temporal_wire`)."""
    return wire_bytes(group)


class ReviewAnswer(NamedTuple):
    """One review call's answer as review-service reads it out of the envelope."""

    reply: str
    answered_by: tuple[str, ...]
    rules_read: int


class ReviewAnswerEnvelopeError(ValueError):
    """A review group's answer did not arrive in the v9 envelope.

    In a consistent deployment it cannot happen: a worker older than the envelope refuses a
    v9 group before running it. One arriving means the two halves disagree, and reading it
    as "nobody named a model" would switch the provenance check off unseen.
    """


def wrap_review_answer(reply: str, answered_by: Iterable[str], *, rules_read: int) -> str:
    """The envelope the host worker hands a review group's answer back in (contract v10)."""
    return json.dumps({
        REVIEW_REPLY_KEY: reply,
        REVIEW_ANSWERED_BY_KEY: sorted({model for model in answered_by if model}),
        REVIEW_RULES_READ_KEY: rules_read,
    })


def unwrap_review_answer(text: str) -> ReviewAnswer:
    """The reply verbatim, who answered it and how many rules it read — or a refusal naming
    the contract."""
    try:
        envelope = json.loads(text)
    except ValueError:
        envelope = None
    reply = envelope.get(REVIEW_REPLY_KEY) if isinstance(envelope, dict) else None
    models = envelope.get(REVIEW_ANSWERED_BY_KEY) if isinstance(envelope, dict) else None
    read = envelope.get(REVIEW_RULES_READ_KEY) if isinstance(envelope, dict) else None
    if (
        not isinstance(reply, str)
        or not isinstance(models, list)
        or not all(isinstance(model, str) for model in models)
        # `bool` is an `int` in Python; a flag in the count's place is a different contract.
        or not isinstance(read, int) or isinstance(read, bool) or read < 0
    ):
        msg = (
            f"the review group's answer is not the v{AGENT_JOB_CONTRACT_VERSION} envelope "
            f"(`{REVIEW_REPLY_KEY}`, `{REVIEW_ANSWERED_BY_KEY}` and `{REVIEW_RULES_READ_KEY}`), "
            f"so who answered it and what it read cannot be told — {WORKER_UPDATE_HINT}"
        )
        raise ReviewAnswerEnvelopeError(msg)
    return ReviewAnswer(reply=reply, answered_by=tuple(sorted(set(models))), rules_read=read)


def review_answer_wire_bytes(wrapped: str) -> int:
    """How many bytes a wrapped answer occupies in the workflow result Temporal carries.

    The result is a string, and Temporal's default converter writes it as JSON — every
    non-ASCII character as a six-byte ``\\uXXXX`` escape, and the envelope's own escapes
    escaped again. Mirrors ``JSONPlainPayloadConverter``; the gate
    `test_a_rule_travels_by_name_and_an_answer_by_size.py` compares it with
    ``DataConverter.default`` itself, so a converter change fails there rather than here.
    """
    return wire_bytes(wrapped)


#: The field names one declaration carries on the wire, keyed by the reader's internal
#: name — the same discipline as `REVIEW_FINDING_FIELDS`, for the same measured reason.
REVIEW_EXAMINED_FIELDS: Final[Mapping[str, str]] = MappingProxyType({
    "file_path": "file",
    "verdict": "verdict",
    "reason": "reason",
})


class ReviewVerdict(StrEnum):
    """What the reviewer did with one file it was given."""

    #: Judged against the rules. Only these files are what an empty findings array
    #: speaks for.
    REVIEWED = "reviewed"
    #: Could not be judged — its change missing or unreadable, the file not where it
    #: should be, or not reached. Recorded as a FAILED unit with the reviewer's reason.
    COULD_NOT_REVIEW = "could_not_review"

    @property
    def vouches(self) -> bool:
        """Whether this verdict vouches for its file — the one that makes a unit CHECKED.

        A verdict that does not vouch lands in front of a person as a failed unit, so it
        must carry its cause: `review_output_schema` requires a non-empty reason exactly
        for these.
        """
        return self is ReviewVerdict.REVIEWED


#: The shape sentence, GENERATED from the field maps rather than typed.
#:
#: A hand-written example agrees with the reader until one of them is edited, and
#: the failure is silent: the reply is well-formed, every item is dropped as
#: "named no file", and the run reports a clean review. Measured on the first
#: version of this pair.
_SHAPE = (
    '  {"' + REVIEW_FINDINGS_KEY + '": [ {'
    + ", ".join(f'"{REVIEW_FINDING_FIELDS[name]}": "..."' for name in
                ("title", "file_path", "fragment", "comment", "category", "rule",
                 "severity"))
    + '} ], "' + REVIEW_EXAMINED_KEY + '": [ {'
    + f'"{REVIEW_EXAMINED_FIELDS["file_path"]}": "...", '
    + f'"{REVIEW_EXAMINED_FIELDS["verdict"]}": "{ReviewVerdict.REVIEWED}", '
    + f'"{REVIEW_EXAMINED_FIELDS["reason"]}": "..."'
    + "} ]}"
)

#: What the model is told to do — the WHOLE instruction, and the ONE declaration.
#:
#: Two readers, and until 2026-09-02 they were unconnected. The host activity
#: SENDS this text; `review_service.domain.unit_identity.ReviewerIdentity` SIGNS
#: it into every unit's fingerprint, folding it by VALUE because the prompt IS
#: what reaches the model. With the text declared in the activity and the
#: signature taking whatever string a caller passed, editing the instruction
#: moved no hash and nothing ever looked stale — precisely the AF-221 shape the
#: `ReviewerIdentity` docstring warns about, reproduced one service over.
#:
#: **It must not become overridable per installation** (ADR-080). A value inside a
#: content hash that a stand can edit gives two installations different
#: identities for one unit, and neither can see that the other disagrees. That is
#: why this is a module constant and not a setting: there is nowhere to override
#: it from, which is a stronger guarantee than a rule saying not to.
#: What the reviewer may reach when it works IN a checkout, declared here beside the
#: instruction that promises it — the two are ONE object (ADR-050: a prompt saying "you can"
#: and a gate saying "you cannot" produce two equally bad outcomes, and the measured half was
#: a model refusing without ever trying the tool).
#:
#: Read-only by construction, and that is what keeps ``bypassPermissions`` safe on this job:
#: no Bash, no Write, no Edit, and not one knowledge-WRITE tool. A reviewer that can store
#: knowledge or create a convention would be editing the rulebook it is judged against.
REVIEW_ALLOWED_TOOLS: Final[str] = ",".join((
    # The tree it stands in.
    "Read", "Grep", "Glob",
    # The system around the change — connections, callers, architecture.
    "mcp__ai-council__brief_me_on",
    "mcp__ai-council__explore_entity",
    "mcp__ai-council__find_usages",
    "mcp__ai-council__get_dependency_graph",
    "mcp__ai-council__search_code",
    "mcp__ai-council__grep_code",
    # The rules and the decisions behind them.
    "mcp__ai-council__check_conventions_before_editing",
    "mcp__ai-council__list_conventions",
    "mcp__ai-council__list_knowledge",
    "mcp__ai-council__get_knowledge",
))


REVIEW_INSTRUCTION = (
    "You are reviewing a change. Judge ONLY the change shown below, against "
    "ONLY the rules given.\n"
    "\n"
    "Answer with ONE JSON object and nothing else:\n"
    f"{_SHAPE}\n"
    "\n"
    "Rules for every finding:\n"
    f"  • `{REVIEW_FINDING_FIELDS['title']}` names the problem in a few plain words "
    "(at most 80 characters), the way a reviewer would title a comment — what is "
    "wrong, not which rule says so.\n"
    f"  • `{REVIEW_FINDING_FIELDS['fragment']}` MUST be copied VERBATIM from the "
    "diff below, including whitespace. A quote that is not in the diff cannot be "
    "placed and will be discarded.\n"
    "  • Do NOT report line numbers. The position is derived from the quote.\n"
    f"  • `{REVIEW_FINDING_FIELDS['severity']}` is one of: critical, high, "
    "medium, low, info.\n"
    f"  • `{REVIEW_FINDING_FIELDS['file_path']}` is one of the paths listed "
    "below, exactly as written.\n"
    "  • Report a rule violation you can point at. Do not report style "
    "preferences, and do not invent a rule that is not listed.\n"
    f"  • `{REVIEW_FINDING_FIELDS['rule']}` is the name of the listed rule the finding "
    "breaks, copied exactly as it stands between « and » at the head of that rule, or "
    "empty when the finding rests on none of the listed rules.\n"
    "\n"
    f"For EVERY file listed below, add one entry to `{REVIEW_EXAMINED_KEY}`: "
    f"`{REVIEW_EXAMINED_FIELDS['verdict']}` is `{ReviewVerdict.REVIEWED}` once you "
    f"have judged that file against the rules, or `{ReviewVerdict.COULD_NOT_REVIEW}` "
    "when you could not — its change is missing or unreadable, the file is not where "
    f"it should be, or you did not get to it — with the "
    f"`{REVIEW_EXAMINED_FIELDS['reason']}` in one sentence. Never mark a file "
    f"`{ReviewVerdict.REVIEWED}` that you did not judge.\n"
    "\n"
    "An empty findings array is a complete answer for the files you marked "
    f"`{ReviewVerdict.REVIEWED}`: if their change does not break any of the rules, "
    f"leave `{REVIEW_FINDINGS_KEY}` empty."
)


#: What is added when the reviewer works INSIDE a checkout with the project graph.
#:
#: Said only then, and that is the whole reason it is a separate string. A prompt that
#: promises tools the run did not grant is the measured half of ADR-050: the model refuses
#: without ever trying, or promises confidently and dies on the gate. The supplied-diff road
#: (source I4) has no tree by construction, so it must not be told it has one.
_REVIEW_INVESTIGATION = (
    "\n"
    "\n"
    "Your working directory is a checkout of this repository — the line after the "
    "rules says at which commit, and whether the change below is already applied in "
    "it — and you have the project's graph. Use them — a change is not judged by "
    "reading its diff alone:\n"
    "  • Read the files around the change. A hunk is an excerpt; the function, the "
    "class and the module it lives in are on disk beside you.\n"
    "  • Follow the connections. `find_usages` and `get_dependency_graph` say who "
    "calls this and what breaks; `explore_entity` and `search_code` find the rest.\n"
    "  • Read what this project already decided. `check_conventions_before_editing` "
    "and `list_conventions` carry its rules; `brief_me_on` and `list_knowledge` carry "
    "the reasoning behind them, including approaches already tried and rejected.\n"
    "\n"
    "Investigating is not optional politeness — a finding that needed the rest of the "
    "function, or the second caller, is exactly the one nobody else will make. But the "
    "QUOTE rule above is unchanged: whatever you investigate, the fragment you report "
    "must still be copied verbatim from the change itself, because that is what places "
    "it. A judgement about code the change does not touch has nowhere to land."
)


def review_output_schema() -> dict[str, Any]:
    """The JSON Schema a reviewer's answer is held to — ``claude --json-schema``.

    DERIVED from the same field map the prompt's example and the reader use
    (`REVIEW_FINDING_FIELDS`, `REVIEW_DEMANDED_FIELDS`) and from the one severity
    scale. A schema written by hand would be the third spelling of the reply's shape,
    and the first two already drifted once (every finding dropped as "named no file"
    while both sides' tests were green).

    What it buys, measured on claude 2.1.280 in the reviewer's own posture with a
    prompt that asked for prose first: the model wrote two paragraphs, read a file,
    then called the CLI's ``StructuredOutput`` tool, and the run's ``result`` event
    carried the schema-valid object in ``structured_output``. The class the live runs
    kept hitting — a correct review reported in prose, four first attempts in six —
    is closed by mechanism rather than by wording, and the instruction is unchanged.

    ``additionalProperties: false`` at both levels: a key the reader ignores is a
    place for the answer to go and be lost.

    The per-file verdicts (`REVIEW_EXAMINED_KEY`) are REQUIRED beside the findings:
    the object alone made "I could not judge this" and "judged, nothing wrong" the
    same bytes, and a verdict that does not vouch must carry its reason
    (`_declaration_schema`). The schema can demand the array; only the reader of it
    knows which files the call was given, so COVERAGE is checked by
    `read_declarations`, not here.
    """
    properties: dict[str, Any] = {
        wire: {"type": "string"} for wire in REVIEW_FINDING_FIELDS.values()
    }
    properties[REVIEW_FINDING_FIELDS["severity"]] = {
        "type": "string", "enum": [member.value for member in Severity],
    }
    # Present is not enough: an empty title is the same missing name, and the CLI
    # refuses it exactly as it refuses an empty `reason` (`_declaration_schema`).
    properties[REVIEW_FINDING_FIELDS["title"]] = {"type": "string", "minLength": 1}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [REVIEW_FINDINGS_KEY, REVIEW_EXAMINED_KEY],
        "properties": {
            REVIEW_FINDINGS_KEY: {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(REVIEW_DEMANDED_FIELDS),
                    "properties": properties,
                },
            },
            REVIEW_EXAMINED_KEY: {
                "type": "array",
                "items": {"anyOf": [_declaration_schema(v) for v in ReviewVerdict]},
            },
        },
    }


def _declaration_schema(verdict: ReviewVerdict) -> dict[str, Any]:
    """One `examined` entry carrying *verdict*: a verdict that does not vouch says why.

    One branch per verdict, joined by ``anyOf``, because the requirement is conditional
    and the CLI enforces it: measured on 2.1.280 (measurement 10), the same prompt —
    "could_not_review, and do NOT include a reason" — came back without a reason in 2
    turns against a schema that only lists the field, and WITH one in 3 against this
    shape, the first attempt refused; an empty reason was refused the same way.
    """
    properties: dict[str, Any] = {
        wire: {"type": "string"} for wire in REVIEW_EXAMINED_FIELDS.values()
    }
    properties[REVIEW_EXAMINED_FIELDS["verdict"]] = {"type": "string", "enum": [verdict.value]}
    required = [REVIEW_EXAMINED_FIELDS["file_path"], REVIEW_EXAMINED_FIELDS["verdict"]]
    if not verdict.vouches:
        properties[REVIEW_EXAMINED_FIELDS["reason"]] = {"type": "string", "minLength": 1}
        required.append(REVIEW_EXAMINED_FIELDS["reason"])
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }


@dataclass(frozen=True)
class Declarations:
    """What a reviewer declared it did with each file, read off its `examined` array.

    ``reviewed`` holds the files it vouched for; ``could_not`` maps each file it said it
    could not judge to its reason. A file in NEITHER was not declared at all — and that
    is a refusal to vouch for it, not a quiet "fine".
    """

    reviewed: frozenset[str] = frozenset()
    could_not: Mapping[str, str] = field(default_factory=dict)

    def verdict_for(self, path: str) -> ReviewVerdict | None:
        """The verdict the reviewer gave this file, or ``None`` when it gave none."""
        declared = _declared_path(path)
        if declared in self.could_not:
            return ReviewVerdict.COULD_NOT_REVIEW
        if declared in self.reviewed:
            return ReviewVerdict.REVIEWED
        return None

    def reason_for(self, path: str) -> str:
        """Why the reviewer could not judge this file — empty when it gave no reason."""
        return self.could_not.get(_declared_path(path), "")

    def undeclared(self, paths: Iterable[str]) -> tuple[str, ...]:
        """The given files that carry no verdict, in the order they were given."""
        return tuple(path for path in paths if self.verdict_for(path) is None)


def _declared_path(raw: str) -> str:
    """A file as the reviewer may write it: the checkout is its cwd, so `./a.py` is
    `a.py`. Nothing else is normalised — a guess at a spelling is a guess at a file."""
    path = raw.strip()
    while path.startswith("./"):
        path = path[2:]
    return path


def read_declarations(items: object) -> Declarations:
    """Read the reviewer's `examined` array — the ONE reader of it.

    Two callers and one rule: the host worker asks for a correction when a file it
    sent went undeclared, and review-service records each unit from it. Two copies of
    "what counts as declared" would drift exactly where a file is spelled differently.

    Conservative on every ambiguity, because the cost is asymmetric: an entry the
    contract does not describe (no file, a verdict it does not know, not an object)
    declares nothing, and a file declared BOTH ways is not vouched for — a reviewer
    that also said it could not judge a file has not judged it.
    """
    reviewed: set[str] = set()
    could_not: dict[str, str] = {}
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, Mapping):
                continue
            raw_path = item.get(REVIEW_EXAMINED_FIELDS["file_path"])
            raw_verdict = item.get(REVIEW_EXAMINED_FIELDS["verdict"])
            if not isinstance(raw_path, str) or not _declared_path(raw_path):
                continue
            try:
                verdict = ReviewVerdict(raw_verdict)
            except ValueError:
                continue
            path = _declared_path(raw_path)
            if verdict is ReviewVerdict.COULD_NOT_REVIEW:
                reason = item.get(REVIEW_EXAMINED_FIELDS["reason"])
                could_not[path] = reason.strip() if isinstance(reason, str) else ""
            else:
                reviewed.add(path)
    return Declarations(
        reviewed=frozenset(reviewed - set(could_not)),
        could_not=could_not,
    )


#: The languages a project may have its review written in (ADR-165): code -> the name the
#: instruction uses. The names are ENGLISH on purpose — the model reads them inside an
#: English instruction, and a person picks one in an English interface — and this map is
#: the one list: review-service offers exactly these codes and refuses any other.
REVIEW_LANGUAGES: Final[Mapping[str, str]] = MappingProxyType({
    "en": "English",
    "ru": "Russian",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
})

#: What a project that chose nothing is reviewed in. English is the language the
#: instruction is written in, so it adds no sentence and moves no fingerprint: the
#: verdicts stored before this setting existed stay signed by the text they were taken
#: under.
DEFAULT_REVIEW_LANGUAGE: Final[str] = "en"


def _language_sentence(name: str) -> str:
    """The one sentence a non-English review adds: WHAT is written in the language, and
    what the reply is MATCHED by, which no language may touch.

    The field names are derived from the same maps the prompt's example and the reader
    use. The second half is not courtesy: the quote places the finding and is compared
    with the diff byte for byte, the file with the listed paths, and severity and verdict
    with fixed vocabularies — a translated quote is a finding nobody can place.
    """
    prose = ", ".join(
        f"`{REVIEW_FINDING_FIELDS[name]}`"
        for name in ("title", "comment", "category", "suggestion")
    )
    return (
        "\n"
        "\n"
        f"Write in {name}. Every {prose} and `{REVIEW_FINDING_FIELDS['reasoning']}`, and "
        f"every `{REVIEW_EXAMINED_FIELDS['reason']}` in `{REVIEW_EXAMINED_KEY}`, is read by "
        f"a person and must be written in {name}. Nothing the reply is matched by is "
        f"translated: the `{REVIEW_FINDING_FIELDS['fragment']}` stays copied verbatim from "
        f"the diff, the `{REVIEW_FINDING_FIELDS['file_path']}` stays exactly as listed, "
        f"`{REVIEW_FINDING_FIELDS['severity']}` and `{REVIEW_EXAMINED_FIELDS['verdict']}` "
        "keep the values given above, and code, identifiers and paths inside your text "
        "stay as they are written."
    )


def review_instruction(*, in_tree: bool, language: str) -> str:
    """The WHOLE instruction the reviewer is sent, blind or sighted.

    One declaration with two callers rather than two literals: the host activity SENDS
    this text and `review_service.domain.unit_identity.ReviewerIdentity` SIGNS it into
    every unit's fingerprint, folding it by VALUE. Two sides composing their own string
    is the AF-221 shape — the signature moves and the prompt does not, or the reverse,
    and nothing reports the divergence.

    ``in_tree`` is one fact read on both sides: the host activity derives it from
    `ReviewGroupInput.material_segments`, which the orchestrator sets exactly when the
    run's address `wants_a_checkout`; review-service's identity derives it from that
    same address. So the posture and the identity cannot disagree about which
    reviewer ran.

    A sighted reviewer and a blind one are DIFFERENT reviewers, so they sign differently
    and a run that gains a tree correctly stales what the blind one stored.

    **Until 2026-09-22 the identity signed the blind text on every road** — this
    paragraph's promise held for the prompt and not for the signature, and
    `_REVIEW_INVESTIGATION` could be edited without staling a single verdict. What
    made that visible was the same day's discovery that the "sighted" reviewer had
    stood in an empty directory all along: the verdicts it stored had to go stale,
    and nothing in the fingerprint could make them.

    ``language`` is the project's choice (ADR-165), one of `REVIEW_LANGUAGES`, and it
    belongs in this ONE text for the same reason the posture does: a sentence the worker
    added on its own would be a prompt the signature does not know, and a verdict written
    in one language would be reused for a project that asked for another. English adds
    nothing (`DEFAULT_REVIEW_LANGUAGE`).

    **What this does NOT do.** It does not translate what Council itself writes around
    the model's words (the comment's "How to fix", "Why", "Lines a–b"), and it cannot
    make the model obey: the sentence asks, and a reply in another language still
    stores. Smoke leg 16y checks one live reply
    (`review-reviewer[line-written-in-the-project-language]`); nothing checks them all.

    Raises ``ValueError`` on a language nobody offers — refused rather than read as
    English, because that fallback would sign an English review with an instruction the
    project never chose.
    """
    name = REVIEW_LANGUAGES.get(language)
    if name is None:
        msg = (
            f"unknown review language {language!r}: the review can be written in one of "
            f"{', '.join(sorted(REVIEW_LANGUAGES))}"
        )
        raise ValueError(msg)
    text = REVIEW_INSTRUCTION + (_REVIEW_INVESTIGATION if in_tree else "")
    if language == DEFAULT_REVIEW_LANGUAGE:
        return text
    return text + _language_sentence(name)


class HunkLines(Protocol):
    """The one thing the material renderer reads off a hunk.

    Structural rather than an import, because there are two producers and the renderer
    must be ONE declaration for both: `review_service.domain.anchoring.Hunk`, which the
    placement matches a quote against, and `ai_council_shared.git_branches.diff_text.DiffHunk`,
    which is what git returned. Neither service can depend on the other's type, and a
    second rendering is exactly the divergence `render_material` exists to prevent.
    """

    @property
    def lines(self) -> tuple[str, ...]: ...


def render_material(hunks: Iterable[HunkLines]) -> str:
    """The text a unit is judged on, from the hunks the placement will read.

    One declaration with two callers, and the reason is the same one written over
    `review_instruction`. The prompt's diff and the structure `anchor_fragment`
    matches against must be the SAME material: rendered twice, a model could quote
    from lines the placer never saw, and every such finding would come back
    unplaceable with nothing to say why.

    Raw diff lines, joined and nothing else — no headers, no hunk markers of our own.
    Whatever git printed is what the model sees and what the placement searches.
    """
    return "\n".join("\n".join(hunk.lines) for hunk in hunks)


@dataclass
class ReviewUnitInput:
    """One file of a review group: its path, its operation, and the hunks to judge.

    ``hunks`` is the MATERIAL when the CALLER supplied it — sources I4 and I5, which
    hand over a diff and have no measurement of their own to re-derive it from. It is
    EMPTY on the road where Council measures the change, and that emptiness is a
    posture rather than a missing value: the whole diff of a five-hundred-file change
    does not fit a Temporal payload, so the worker reads the group's own few files out
    of the checkout it stands in, between ``ReviewGroupInput``'s two ends.

    Either way the material a finding may quote from is the DIFF and never the tree,
    which is the guard `review_service.domain.anchoring` places against: a model that
    cannot name a changed line cannot point at one. A sighted reviewer reads the tree
    to UNDERSTAND the change; it still quotes the diff.

    ``previous_path`` is the other side of a rename, carried for one reason: the
    pathspec the worker builds needs BOTH ends or ``-M`` cannot match the rename, and
    the file comes back as a fresh addition with every line prefixed ``+``. It is
    deliberately not part of what the unit IS — see `unit_identity.UnitKey`, where
    folding it in would re-review a thousand untouched files after a refactor.
    """

    path: str = ""
    operation: str = ""
    hunks: str = ""
    previous_path: str = ""


@dataclass
class ReviewGroupInput:
    """Input for ``run_review_group`` — one model call over one directory's units.

    The group, not the unit, is the unit of CALL: judging a file with its siblings
    out of sight is worse review, and the grouping that decides this already exists
    upstream (`review_service.domain.grouping`). The group's anchor travels so the
    prompt can say what these files have in common.

    ``rules`` are the review-audience conventions applying to this group, already
    filtered and read by the caller. They arrive as TEXT rather than as something for
    the agent to fetch, and that survives the sighted posture: a rule the reviewer
    looked up itself would be a rule the run cannot say it judged against, and the
    fingerprint signs the rule TEXTS, so a set assembled agent-side could not be
    signed at all.
    """

    anchor: str = ""
    units: list[ReviewUnitInput] = field(default_factory=list)
    #: Rule BODIES carried inline — what every group carried until contract v10. A dispatch
    #: composed since then carries none and names its rules in `rule_refs` instead; the field
    #: stays for the groups a deploy window can still hold, and the worker reads both, inline
    #: first.
    rules: list[str] = field(default_factory=list)
    #: The rules this group is judged against, by NAME (`staging.staged_rule_name` of each
    #: rule's identity token), in the order the prompt lists them (ADR-169). Their bodies are in
    #: the ``review-rules`` staging area, written by the orchestrator before any dispatch; a name
    #: the worker cannot read refuses the group before a model is spent.
    rule_refs: list[str] = field(default_factory=list)
    #: SEGMENTS of the review material root, never an absolute path — and the reason is
    #: measured, not stylistic. ``/clones`` is a BIND mount
    #: (``source=/home/<user>/.ai-council/clones``, verified on the live stand), so the
    #: orchestrator that composes this sees ``/clones/...`` and the HOST worker that spends
    #: it sees ``/home/<user>/.ai-council/clones/...``. An absolute path would cross the seam
    #: and arrive as "no such directory", with a message about a directory rather than about
    #: the boundary that broke it.
    #:
    #: Each side joins these onto ITS OWN ``StagingArea(clones_dir, REVIEW_MATERIAL_AREA)``,
    #: which is also what keeps `ensure_material`'s guarantee intact one hop out: a caller
    #: cannot NAME the analysis clone here, because there is no field for a directory.
    #:
    #: EMPTY is a posture, not a missing value: the supplied-diff road (source I4) has no
    #: tree by construction, so it sends nothing and the reviewer stays blind — which is the
    #: honest answer there and the wrong one everywhere else.
    material_segments: list[str] = field(default_factory=list)
    #: The owner-scoped session token the reviewer reads the graph with (design fork 16).
    #: Minted INSIDE the stack by the orchestrator; this worker never holds the secret that
    #: makes it, only the token itself, and it deletes the rendered config after the run.
    #: Empty means "no graph" — the reviewer still judges, it just cannot look anything up.
    mcp_token: str = ""
    #: The two commits this group is judged BETWEEN, when the worker must read the
    #: material itself. Both empty on the supplied roads, where the caller's own hunks
    #: travel on the units and re-deriving them would review a different change.
    #:
    #: Adopted from the run's overlay watermark, which IS this diff's two ends and is
    #: read from the graph rather than from a caller — so nobody can aim the reviewer's
    #: read at a commit the line never had. The same two ends reach `diff_hunks` again
    #: later through `measure_review_hunks`, which is what keeps the text the model was
    #: shown and the structure a finding is placed against the SAME material.
    base_sha: str = ""
    head_sha: str = ""
    #: SEGMENTS of the tree the reviewer STANDS IN — ``[project_id, repo_id, run]`` under
    #: ``StagingArea(clones_dir, REVIEW_CHECKOUT_AREA)``, joined by each side onto its own
    #: root for the reason `material_segments` above carries. A plain checkout of
    #: ``head_sha`` written by the orchestrator for this run and held for its budget
    #: (`ai_council_shared.review_checkout`).
    #:
    #: Separate from `material_segments` because the two are different directories with
    #: different jobs: the material root is the git repository the worker reads the DIFF
    #: out of, and holds `.git` and nothing else; this is what the model's Read, Grep and
    #: Glob see. Until 2026-09-22 the cwd WAS the material root, so the sighted reviewer's
    #: tools found an empty directory under a prompt promising the whole module.
    #:
    #: EMPTY beside non-empty `material_segments` is a refusal on the worker, never a
    #: fall-back to the material root: that fall-back is the empty directory again.
    checkout_segments: list[str] = field(default_factory=list)
    #: The reviewer this group is judged by — the project's choice (ADR-165) and the SAME
    #: string review-service signs the verdicts with (`ReviewerIdentity.reviewer_class`),
    #: passed to ``claude --model``. Required: until 2026-09-22 the worker ran its own
    #: configured model, so a run asked for Opus 5 was judged by the worker's own
    #: ``claude_model`` and stored as the former. The empty default is not a fallback — the worker REFUSES a
    #: group that names no model (`activities.review._require_model`), before anything
    #: is read or spent; it exists only because a dataclass field after defaulted ones
    #: needs one.
    model: str = ""
    #: The language the review is written in — one of `REVIEW_LANGUAGES`, the SAME code
    #: review-service signs the verdicts with (`review_instruction(language=...)`). The
    #: empty default is not English: the worker hands it to `review_instruction`, which
    #: refuses a language nobody offers, so a payload without one fails by name before a
    #: model is spent rather than reviewing in a language the signature never named.
    language: str = ""
    contract_version: int = AGENT_JOB_CONTRACT_VERSION


#: The key the second-pass judge must put its refutations under.
SECOND_PASS_REFUTED_KEY: Final[str] = "refuted"

#: Internal name -> wire name for one refutation, the same discipline as
#: :data:`REVIEW_FINDING_FIELDS` and for the same measured reason: two literals
#: agree until one is edited, and the divergence is SILENT — a well-formed reply
#: whose every item is dropped reads as "the judge found nothing to remove",
#: which is the one answer that lets a run publish itself unconfirmed.
SECOND_PASS_FIELDS: Final[Mapping[str, str]] = MappingProxyType({
    # WHICH finding, by the number printed beside it in the prompt (1-based).
    "index": "finding",
    # The line of the diff that refutes it, copied verbatim. Required, and it is
    # the guard rather than a courtesy: a refutation whose evidence is not in the
    # change is not grounded, and this one field is what lets the reader check.
    "evidence": "line",
})

#: Both keys are required. Neither is optional and the asymmetry with
#: `REVIEW_REQUIRED_FIELDS` is deliberate: a finding can be useful with parts
#: missing, a refutation cannot. Without `finding` nothing knows what it removes;
#: without `line` nothing can tell a grounded refutation from an assertion.
SECOND_PASS_REQUIRED_FIELDS: Final[tuple[str, ...]] = (
    SECOND_PASS_FIELDS["index"],
    SECOND_PASS_FIELDS["evidence"],
)

_SECOND_PASS_SHAPE = (
    '  {"' + SECOND_PASS_REFUTED_KEY + '": [ {'
    + '"' + SECOND_PASS_FIELDS["index"] + '": 1, '
    + '"' + SECOND_PASS_FIELDS["evidence"] + '": "..."'
    + "} ]}"
)

#: What the second-pass judge is told to do — the WHOLE instruction, one
#: declaration, generated shape.
#:
#: The task is deliberately NARROW, and the narrowness is the entire safety
#: argument. This pass REMOVES review comments, so every error it makes is a
#: defect that ships. It is therefore not asked whether a finding is important,
#: well-written, or worth a person's time — only whether a line of this change
#: DIRECTLY REFUTES it, and it must copy that line out to say so.
SECOND_PASS_INSTRUCTION = (
    "You are re-checking review comments against the change they were written "
    "about. Your ONLY question is whether a line of the diff below directly "
    "REFUTES a comment — that is, shows the comment is factually wrong about "
    "this change.\n"
    "\n"
    "Answer with ONE JSON object and nothing else:\n"
    f"{_SECOND_PASS_SHAPE}\n"
    "\n"
    "Rules:\n"
    f"  \u2022 `{SECOND_PASS_FIELDS['index']}` is the number printed beside the "
    "comment below.\n"
    f"  \u2022 `{SECOND_PASS_FIELDS['evidence']}` MUST be copied VERBATIM from "
    "the diff below. A refutation whose line is not in the diff is discarded and "
    "the comment is kept.\n"
    "  \u2022 Refute ONLY what the diff contradicts. A comment you merely "
    "disagree with, find unimportant, or cannot verify is NOT refuted.\n"
    "  \u2022 One entry per comment at most.\n"
    "\n"
    "An empty array is the expected answer and a complete one: if no line of "
    f'this change refutes any comment, say `{{"{SECOND_PASS_REFUTED_KEY}": []}}`.'
)


def second_pass_output_schema() -> dict[str, Any]:
    """The JSON Schema the second-pass judge's verdict is held to.

    Derived from `SECOND_PASS_FIELDS` / `SECOND_PASS_REQUIRED_FIELDS` for the reason
    `review_output_schema` gives. The number is an INTEGER from 1: it names the
    comment as printed beside it in the prompt, and the reader refuses a verdict whose
    numbers fall outside the list it showed — a judge counting a different list is not
    grounded.
    """
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [SECOND_PASS_REFUTED_KEY],
        "properties": {
            SECOND_PASS_REFUTED_KEY: {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(SECOND_PASS_REQUIRED_FIELDS),
                    "properties": {
                        SECOND_PASS_FIELDS["index"]: {"type": "integer", "minimum": 1},
                        SECOND_PASS_FIELDS["evidence"]: {"type": "string"},
                    },
                },
            },
        },
    }


@dataclass
class JudgedFinding:
    """One review comment as the second-pass judge is shown it.

    A PROJECTION of `review_service.domain.finding.ReviewFinding`, not the thing
    itself: the judge sees what it needs to test the claim against the diff and
    nothing that would steer it. ``severity`` is absent ON PURPOSE — this pass
    decides whether a comment is WRONG, never whether it matters, and a judge
    shown "info" starts refuting trivia to be helpful.

    ``number`` is what travels back in the reply. Assigned by the caller when it
    builds the list, 1-based, so the prompt a person could read and the answer a
    machine parses use one identifier.

    ``location`` is FORMATTED by the caller rather than being a path and an
    optional line number here. A finding legitimately has no line — it can be
    about the change as a whole — and an ``int`` field would have to spell that
    absence as ``0``, which is both a line number that cannot exist and the exact
    zero-for-absent shape this project keeps paying for. The producer knows
    whether there is a line; it says so in words.
    """

    number: int = 0
    location: str = ""
    comment: str = ""
    reasoning: str = ""


@dataclass
class SecondPassInput:
    """Input for ``run_second_pass`` — one model call over one run's findings.

    ONE call over the whole run rather than one per group, and that is a decision
    about EVIDENCE rather than about cost: ground B is "a line of this change
    refutes the claim", and the line that refutes a finding is frequently in a
    different file from the finding. Splitting by group would hide exactly the
    evidence the pass exists to find.

    ``hunks`` is the whole change as text, assembled by the caller from the same
    material the first pass judged. The posture is identical — no tools, no MCP,
    no checkout — and for the identical reason: the judge must ground its
    refutation in a quote the caller can check, and a judge with the repository
    can quote anything.

    **WITHDRAWN 2026-09-02, and kept because its expiry is the lesson.** This
    docstring said: *"No contract-version bump ships with this type, and that is
    the safe direction rather than an oversight. A bump makes the host worker
    refuse EVERY job of its queue until it is redeployed; a new activity name on
    an old worker fails one dispatch, by name."*

    Both halves were true of THIS type and the file was bumped to v3 hours later
    for a different one. The reasoning does not survive the move, and the reason
    it does not is worth more than the sentence: a version is a property of the
    CONTRACT, not of the message that prompted the change, so "my addition needs
    no bump" is never a statement anyone can keep.

    And the bump that arrived is better argued than the omission. Adding a FIELD
    is not adding a NAME: an old worker decodes the new payload cleanly, ignores
    what it does not know, and reports ordinary success over work it did not do —
    a blind review byte-identical to a sighted one. A loud refusal of the whole
    queue is cheaper than one silent wrong answer. A new activity name has no
    such failure: an old worker cannot pretend to have run it.

    What follows for a reader here: the second pass, like every other job on that
    queue, now needs the host worker redeployed before it can run at all.
    """

    findings: list[JudgedFinding] = field(default_factory=list)
    hunks: str = ""
    contract_version: int = AGENT_JOB_CONTRACT_VERSION


# ---------------------------------------------------------------------------
# Results — the other half of the same contract (AF-253)
# ---------------------------------------------------------------------------
#
# These lived as TWO copies each: one in the orchestrator's activity module, one in the
# agent-job worker. The copies were matched STRUCTURALLY by Temporal's data converter, and the
# docstrings said so as a decision — "the orchestrator defines its OWN dataclass with matching
# field names, so there is no cross-package import".
#
# That decision was made before the INPUTS moved here. Once `TicketDistillInput` crossed the
# package boundary, the argument that a result could not was gone, and what remained was two
# definitions obliged to agree with nothing connecting them: a field added on one side reaches
# the converter as an unknown name and is silently dropped, which is the failure the contract
# version exists to make loud.


@dataclass
class IngestFileResult:
    """One document's ingest outcome, returned by the host ``run_document_ingest``."""

    file_id: str = ""
    status: str = "failed"  # "ingested" | "failed" | "skipped"
    entries_written: int = 0
    error: str = ""
    #: Did the run that produced this row need a second pass to report a usable summary?
    #: A property of the RUN, so every row of one batch carries the same value. ``None`` means
    #: "not measured" — the state of rows written before the field existed, which is NOT the
    #: same as "no correction was needed".
    corrected: bool | None = None
    #: How many passes the run cost. The price beside the signal, never instead of it.
    attempts: int = 0
    #: Tools the agent reached for and did not get, as the runner observed them. A
    #: property of the RUN, so every row of one batch carries the same list.
    #:
    #: Empty is the ordinary case AND what an un-restarted host worker reports, because
    #: Temporal's JSON converter fills a missing field from the default. The contract
    #: version is deliberately NOT bumped for this: a bump makes the whole host queue
    #: refuse until the operator restarts the worker, which is a heavy price for an
    #: observability field. The cost is named where it is read instead — the admin
    #: screen's "what this does not watch" section says a silent list can also mean a
    #: worker older than this field.
    refused_tools: list[str] = field(default_factory=list)


@dataclass
class TicketDistillResult:
    """One ticket's distill outcome, returned by the host ``run_ticket_distill``."""

    external_id: str = ""
    status: str = "failed"  # "distilled" | "failed"
    title: str = ""
    #: How many knowledge entries this run created or updated — **the model's own
    #: word for it**, parsed out of the summary it ends its turn with. Nothing here
    #: verifies it, and that limit belongs beside the field rather than in a report:
    #: a productivity metric built on this would measure what the model SAYS it did.
    #:
    #: Measured 2026-09-09 on a live run of ticket #10784: the base already covered
    #: the ticket accurately, the agent correctly wrote nothing and said so in prose —
    #: and reported 1, naming the fqn of an entry it had only READ. The instruction
    #: then covered "created" and "updated" and left the third case unnamed; it now
    #: names it, and the same ticket re-ran to 0. That is a better self-report, not a
    #: measurement: the check that would BE one is to count this run's
    #: ``store_knowledge`` calls in `mcp_tool_call` telemetry and compare — and it must
    #: normalise the session id first, which the mcp-server rewrites to
    #: ``{id}-resumed-N`` without telling the caller.
    entries_written: int = 0
    error: str = ""
    #: FQN of the primary knowledge note the agent wrote (for the DISTILLED_FROM link and the
    #: ticket record). Empty when the agent reported none.
    knowledge_fqn: str = ""
    #: Same meaning as on :class:`IngestFileResult` — a property of the run, and ``None`` is
    #: "not measured" rather than "nothing to correct".
    corrected: bool | None = None
    attempts: int = 0
    #: Tools the agent reached for and did not get, as the runner observed them. A
    #: property of the RUN, so every row of one batch carries the same list.
    #:
    #: Empty is the ordinary case AND what an un-restarted host worker reports, because
    #: Temporal's JSON converter fills a missing field from the default. The contract
    #: version is deliberately NOT bumped for this: a bump makes the whole host queue
    #: refuse until the operator restarts the worker, which is a heavy price for an
    #: observability field. The cost is named where it is read instead — the admin
    #: screen's "what this does not watch" section says a silent list can also mean a
    #: worker older than this field.
    refused_tools: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Knowledge review (ADR-195, KC-2.4)
# ---------------------------------------------------------------------------


@dataclass
class KnowledgeReviewSymbol:
    """A piece of code an entry speaks of, as the line under review has it.

    ``start_line``/``end_line`` are 0 when unknown; ``fingerprint_checked`` is "" when no position
    of the entry was ever checked on it; ``present`` is False when the line no longer has it. A
    symbol whose fingerprint now differs from the one checked, or that is gone, is what CHANGED —
    the subject of a code task (`changed`).
    """

    identity: str = ""
    name: str = ""
    kind: str = ""
    file_path: str = ""
    start_line: int = 0
    end_line: int = 0
    fingerprint_now: str = ""
    fingerprint_checked: str = ""
    present: bool = True

    @property
    def changed(self) -> bool:
        """Checked once, and different or gone now."""
        return bool(self.fingerprint_checked) and (
            not self.present or self.fingerprint_now != self.fingerprint_checked
        )


#: What a knowledge reviewer is asked (KC-2.19, R-KR-50). ``code``: the code an entry's position
#: was checked on changed on its line — does the entry still hold at the new code? The evidence is
#: the diff of what changed. ``pair``: a newer entry resembles another of its line — does it
#: replace the other, dispute it, or stand alongside? The evidence is both texts.
KNOWLEDGE_REVIEW_TASK_CODE: Final = "code"
KNOWLEDGE_REVIEW_TASK_PAIR: Final = "pair"
KNOWLEDGE_REVIEW_TASKS: Final = (KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR)

#: Which of the two tiers of one review answered a task (KR-8). ``short`` — one model with no tools
#: over the material the worker assembled; ``agent`` — the model in the line's checkout with the
#: read-only tools, asked only about the code tasks the short call could not settle. A pair task is
#: only ever ``short``. "" — a worker older than the field, so a reader cannot tell which answered.
TIER_SHORT: Final = "short"
TIER_AGENT: Final = "agent"
KNOWLEDGE_REVIEW_TIERS: Final = (TIER_SHORT, TIER_AGENT)
#: A tier of the JOURNAL, not of the worker (KR-12): the verdict was carried to a new commit by the
#: sweep, and no model was asked — nothing the verdict read moved and its quotes are still in the code.
#: Never on the wire to the worker, so `KNOWLEDGE_REVIEW_TIERS` does not hold it.
TIER_CARRY: Final = "carry"
#: A tier of the JOURNAL, not of the worker (KR-14): a verdict recorded after its line moved on from
#: the commit checked had the code it names completed by the sweep from git — a symbol whose file did
#: not change between the two commits has the same fingerprint at both. No model was asked.
TIER_MEASURED: Final = "measured"


@dataclass
class KnowledgeReviewItem:
    """One task of a run: an entry, why it is asked about, and the evidence it is asked over.

    No body travels here: the entry's is ``body_ref`` in the run's material directory
    (``KnowledgeReviewInput.material_segments``), staged by the orchestrator, and so are the other
    entry of a ``pair`` task (``other_body_ref``) and the diff of a ``code`` task
    (``evidence_ref``). One entry in this base weighs 410 KB, and a run carries several — bodies in
    the message would put the run at the mercy of Temporal's blob wall, the same reason rules
    travel by name (ADR-169).
    """

    request_fqn: str = ""
    #: `KNOWLEDGE_REVIEW_TASK_CODE` or `KNOWLEDGE_REVIEW_TASK_PAIR`.
    task: str = KNOWLEDGE_REVIEW_TASK_CODE
    entry_fqn: str = ""
    entry_title: str = ""
    entry_type: str = ""
    #: The entry's content_hash in the state the request was raised for, and its hash now.
    entry_hash: str = ""
    current_hash: str = ""
    content_chars: int = 0
    body_ref: str = ""
    #: When the version of the entry under review was written — "" when unknown.
    entry_written_at: str = ""
    reasons: list[str] = field(default_factory=list)
    affected_patterns: list[str] = field(default_factory=list)
    #: The entry's status when it is a program's entry (`knowledge_review.program_status`, ADR-236) —
    #: "" for any other entry. Read off its tags when the body is staged.
    entry_program_status: str = ""
    # --- a code task ---
    #: The commit the entry's position was checked on — the diff runs from it to the run's commit.
    #: "" when nothing says, and then there is no diff, only the changed symbols.
    from_commit: str = ""
    #: A probe asked with a diff whose entry holds (R-KR-08): the commit the entry was written over —
    #: the run diffs from the parent of the last change of its files at or before it. The orchestrator's
    #: alone: the worker reads the staged diff, never this.
    diff_before: str = ""
    symbols: list[KnowledgeReviewSymbol] = field(default_factory=list)
    #: How many symbols the entry speaks of — more than ``symbols`` when the list was capped.
    symbols_total: int = 0
    #: The staged diff of the changed symbols, by name in the material directory; "" — none was
    #: staged, and ``evidence_note`` says why.
    evidence_ref: str = ""
    #: What the evidence leaves out, or why there is none — told to the reviewer as it stands.
    evidence_note: str = ""
    # --- a pair task ---
    other_entry_fqn: str = ""
    other_entry_title: str = ""
    other_entry_type: str = ""
    other_entry_hash: str = ""
    other_content_chars: int = 0
    other_body_ref: str = ""
    other_written_at: str = ""
    other_entry_program_status: str = ""


@dataclass
class KnowledgeReviewInput:
    """Input for ``run_knowledge_review`` — one run: one line's checkout, a few of its entries.

    ``mcp_token`` is the knowledge reviewer's own: the project owner's identity narrowed by the
    signed ``read_only`` claim, reading as ``branch`` (``reads_branch``) — the gateway refuses
    it every write (R-KR-40). ``commit`` is what the checkout holds.
    """

    project_id: str = ""
    run_id: str = ""
    repo_id: str = ""
    branch: str = ""
    commit: str = ""
    checkout_segments: list[str] = field(default_factory=list)
    material_segments: list[str] = field(default_factory=list)
    items: list[KnowledgeReviewItem] = field(default_factory=list)
    model: str = ""
    language: str = ""
    mcp_token: str = ""
    contract_version: int = AGENT_JOB_CONTRACT_VERSION


@dataclass
class KnowledgeReviewVerdict:
    """What the run says about one entry it was given.

    ``outcome`` is one of ``KNOWLEDGE_REVIEW_OUTCOMES``; ``answer_json`` carries the reviewer's
    verdict for the entry, as it answered it, only when the outcome is ``answered``; ``cause``
    says why for every other outcome. An ``answered`` verdict's every ground was found word for word
    in its source (R-KR-16): one whose ground was not is not accepted, and fails with the unfound
    quotes named, like a verdict that rests on no ground at all.
    """

    request_fqn: str = ""
    entry_fqn: str = ""
    outcome: str = ""
    answer_json: str = ""
    cause: str = ""
    #: A ``failed`` verdict: whose failure it was — `FAILED_BY_INSTRUMENT` or `FAILED_BY_REVIEWER`;
    #: "" from a worker older than the field.
    failure_kind: str = ""
    #: Which tier answered it — `TIER_SHORT` or `TIER_AGENT` (KR-8); "" from a worker older than the
    #: field, which asked the agent for everything.
    tier: str = ""


@dataclass
class KnowledgeReviewToolFailure:
    """A search of the reviewer's that failed it (R-KR-12).

    ``observed`` is True when the RUNNER saw the tool answer with an error, False when the
    reviewer reported a search that came back empty where it then found the data another way —
    the two are different evidence, and the record keeps them apart.
    """

    tool: str = ""
    query: str = ""
    why: str = ""
    observed: bool = False


#: The run's word on one entry. ``answered`` is a verdict to store as a proposal; the others carry
#: a cause and apply nothing. A run whose job never reached a worker is the orchestrator's to name.
KNOWLEDGE_REVIEW_ANSWERED: Final = "answered"
KNOWLEDGE_REVIEW_COULD_NOT_REVIEW: Final = "could_not_review"
KNOWLEDGE_REVIEW_REFUSED: Final = "refused"
KNOWLEDGE_REVIEW_FAILED: Final = "failed"
KNOWLEDGE_REVIEW_OUTCOMES: Final = (
    KNOWLEDGE_REVIEW_ANSWERED, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, KNOWLEDGE_REVIEW_REFUSED,
    KNOWLEDGE_REVIEW_FAILED,
)

#: Whose failure a ``failed`` verdict is. ``instrument`` — Council's own code could not do its part
#: (a checkout, a token, a body, a source it could not read): asked again once that code has changed
#: (`claim_review_queue.reopen_instrument_failures`). ``reviewer`` — the model gave no usable or
#: grounded answer: final after its attempts, like before.
FAILED_BY_INSTRUMENT: Final = "instrument"
FAILED_BY_REVIEWER: Final = "reviewer"
#: Where a failure happened: in the host worker's run, or in the orchestrator around it.
FAILED_IN_WORKER: Final = "worker"
FAILED_IN_ORCHESTRATOR: Final = "orchestrator"


@dataclass
class KnowledgeReviewOutcome:
    """What one knowledge-review run produced — one verdict per entry it was given.

    **Its nested types must be importable from the SAME module as this one**, and that is not
    tidiness. Temporal decodes a result inside the workflow sandbox using `get_type_hints`
    against the DEFINING module's globals; a forward reference to a type whose module is absent
    from the sandbox does not evaluate, the workflow TASK fails, no exception reaches the
    workflow, and Temporal retries it about once a minute forever. That happened to the
    contradiction judge's outcome (AF-127) and showed only when a run came back carrying
    verdicts — an empty outcome has no nested reference to resolve.
    """

    verdicts: list[KnowledgeReviewVerdict] = field(default_factory=list)
    #: Why the run as a whole produced less than an answer per entry, or "".
    problem: str = ""
    refused_tools: list[str] = field(default_factory=list)
    tool_failures: list[KnowledgeReviewToolFailure] = field(default_factory=list)
    #: The models the endpoint said answered (ADR-166).
    answered_by: list[str] = field(default_factory=list)
    #: The fingerprint of the prompt this worker's code builds (`knowledge_review_prompt_identity`,
    #: R-KR-20); "" from a worker older than the field — a measurement cannot be matched to it.
    prompt_identity: str = ""
    #: The identity of the worker's review code that ran (`code_identity`) — what a request failed by
    #: the instrument is compared against before it is asked again; "" from an older worker.
    worker_identity: str = ""
    corrected: bool | None = None
    attempts: int = 0
