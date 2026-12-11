"""What the knowledge reviewer is asked, and how its answer is read (ADR-195, KC-2.4, KC-2.19).

One module for the question and the shape of the answer, read by both halves: the orchestrator
builds the job from a lease (`agent_job_contract.KnowledgeReviewInput`), the host worker builds the
prompt and the schema from it and reads the answer back. Nothing restates the shape.

## What it does not do

- It asks no open question. The reviewer is never asked whether everything an entry says is true
  (KC-D7): it is given a TASK — a reason and the evidence for it — and answers that task's one
  question. Which tasks are set, and when, is the sweep's (`claim_reviews`).
- It does not read a ground's source. It holds the RULE a ground is judged by (`quote_found`,
  `unfound_grounds`, R-KR-16) and takes the reader as an argument: the host worker reads the
  bodies, the diff, the checkout and a related entry through the gateway. Here an answer must CARRY
  at least one quote — an answer resting on nothing is refused before it is stored — except a pair
  answered `alongside`: it marks nothing, so a quote under it would prove nothing (KR-58).
- It applies nothing. An answer read here becomes MARKS on the entry (`marks_of`, R-KR-48) when the
  applier writes it; the entry's text is never changed and the entry is never hidden.
- It cannot tell a reviewer that looked from one that guessed: an answer of the right form is
  accepted on its form. A mark stands on one model's word unless the project names a second
  opinion (R-KR-51), and that one is of the same vendor (Q-KR-04).
- The diff of a code task is the change of what the entry was checked on — the symbols the product
  knows it is bound to. What the entry's truth depends on beyond them, the reviewer must find.

## What it does

Two task forms (R-KR-50):

- **code** — the code an entry's position was checked on changed on its line. The evidence is the
  diff of what changed; the question is whether the entry still holds at the line's code. The
  question is about the entry, the diff is its evidence (R-KR-08); "the code does more than the
  entry says" is not outdated (R-KR-10).
- **pair** — a newer entry resembles another entry of its line. The evidence is both texts; the
  question is whether the newer one replaces the other, disputes it, or stands alongside (R-KR-43).

An answer names, per task, what it found and the verbatim grounds it rests on (R-KR-09, R-KR-16).
A task the reviewer could not answer is said so, with the reason, instead of guessed. Searches that
failed it are reported (R-KR-12).
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Final

from ai_council_shared.agent_job_contract import (
    FAILED_BY_INSTRUMENT,
    FAILED_BY_REVIEWER,
    KNOWLEDGE_REVIEW_TASK_CODE,
    KNOWLEDGE_REVIEW_TASK_PAIR,
    TIER_AGENT,
    TIER_SHORT,
    KnowledgeReviewInput,
    KnowledgeReviewItem,
    KnowledgeReviewSymbol,
)
from ai_council_shared.model_ids import model_without_context_qualifier
from ai_council_shared.program_status import plan_refusal, program_words
from ai_council_shared.program_status import program_status as program_status
from ai_council_shared.revision_conflict_review import CONFLICT_WORDS, REASON_REVISION_CONFLICT, conflict_head

#: The answer object's array of per-task verdicts, and of the searches that failed the reviewer.
ANSWER_KEY: Final = "verdicts"
SEARCH_FAILURES_KEY: Final = "search_failures"

REVIEWED: Final = "reviewed"
COULD_NOT_REVIEW: Final = "could_not_review"
TASK_OUTCOMES: Final = (REVIEWED, COULD_NOT_REVIEW)
#: The SHORT CALL's third outcome (KR-8, `TIER_SHORT`): the material it was handed does not settle
#: the question. The short call is asked about pairs only (KR-65), and a pair is never escalated (two
#: texts are all there is to read), so an escalated pair is closed `could_not_review` with the short
#: call's own reason. It stays in the short call's schema and instruction because those texts are part
#: of what a measurement of the reviewer describes, and the route did not change them. The agent tier
#: may not answer it at all: it has nothing left to escalate to.
OUTCOME_ESCALATE: Final = "escalate"

#: The kinds of an entry a code task names — the same three as
#: `graph_service.domain.claims.ClaimKind`, held equal by a gate (the services do not import each
#: other).
CLAIM_KINDS: Final = ("code_description", "decision", "measurement")
#: Whether the entry still holds at the line's code, as a code task answers it.
HOLDS: Final = "yes"
OUTDATED: Final = "no"
NOT_CHECKABLE: Final = "not_checkable"
STILL_HOLDS: Final = (HOLDS, OUTDATED, NOT_CHECKABLE)
DIVERGENCES: Final = ("promised_not_done", "direct_contradiction")
#: What the newer entry of a pair task is to the other one.
REPLACES: Final = "replaces"
REPLACED_BY: Final = "replaced_by"
DISPUTES: Final = "disputes"
ALONGSIDE: Final = "alongside"
PAIR_RELATIONS: Final = (REPLACES, REPLACED_BY, DISPUTES, ALONGSIDE)
#: Where a ground's words are: the diff of a code task, the entry a task is about, the other entry
#: of a pair task, a file of the line's checkout, another entry read through the gateway.
GROUND_SOURCES: Final = ("diff", "entry", "other_entry", "code", "related_entry")
_SOURCES_OF: Final[Mapping[str, tuple[str, ...]]] = {
    KNOWLEDGE_REVIEW_TASK_CODE: ("diff", "entry", "code", "related_entry"),
    KNOWLEDGE_REVIEW_TASK_PAIR: ("entry", "other_entry", "code", "related_entry"),
}
#: A source the SHORT CALL could not have looked anything up in: it has no tools, so there is no
#: gateway read and no other entry to fetch (KR-8). Its instruction does not offer it either —
#: offering a source a tier cannot reach is how an answer comes back resting on nothing.
_NO_TOOLS_SOURCE: Final = "related_entry"


def sources_of(task: str, tier: str = TIER_AGENT) -> tuple[str, ...]:
    """Where a ground of this task may be, on this tier (R-KR-16).

    The agent stands in the checkout with the read-only tools, so it may quote a related entry it
    read through the gateway. The short call was handed everything it has.
    """
    allowed = _SOURCES_OF.get(task, GROUND_SOURCES)
    if tier == TIER_SHORT:
        return tuple(source for source in allowed if source != _NO_TOOLS_SOURCE)
    return allowed


#: Which tier is asked about a task, by the task's kind (KR-65) — the one place this is decided: the
#: host worker splits a run by it and the fingerprint renders each tier's prompt by it. A pair is the
#: short call's — two texts are all there is to read; a code task is the agent's, which reads the code in
#: its checkout. The short call is not asked about code at all: on the same 40 runs it did not pay for
#: itself even where it settled everything (KR-60, `knowledge/note/ccce98955cc34b3384e3dddf2731af66`).
TIER_OF_TASK: Final[Mapping[str, str]] = MappingProxyType({
    KNOWLEDGE_REVIEW_TASK_PAIR: TIER_SHORT,
    KNOWLEDGE_REVIEW_TASK_CODE: TIER_AGENT,
})


def tier_of(task: str) -> str:
    """The tier asked about a task of this kind (`TIER_OF_TASK`); a task of no kind this module knows is
    a code task, the way its prompt block and its answer are read."""
    return TIER_OF_TASK.get(task, TIER_OF_TASK[KNOWLEDGE_REVIEW_TASK_CODE])


#: The short call's tool surface, named so the prompt's fingerprint carries it: nothing at all —
#: `build_agent_argv` takes an empty `allowed_tools` as its one-shot posture (no `--allowedTools`,
#: no MCP servers). A constant rather than a bare "" at the call site, because the fingerprint of
#: what the reviewer is told has to move when the surface does (R-KR-20).
SHORT_CALL_TOOLS: Final = ""

#: The longest `what` an answer may give — `claims.MARK_WORDS_LIMIT`, held equal by a gate: it is
#: what a reader is told beside the entry, not a retelling of it.
MARK_WORDS_LIMIT: Final = 400
#: The longest entry one review reads whole. Above it the entry is not sent to a model at all: the
#: run says so, by size, rather than spending a model on a fraction of it. The largest entry
#: measured is 410 194 characters, a curation history rather than a claim.
ENTRY_MAX_CHARS: Final = 160_000
#: The longest diff one code task carries. A change bigger than this is staged hunk by hunk while
#: it fits — the hunks of the changed symbols first — and the task names what was left out
#: (`KnowledgeReviewItem.evidence_note`); the reason is recorded with the answer (`evidence_kind`, KR-15).
EVIDENCE_MAX_CHARS: Final = 40_000


def oversized_reason(chars: int) -> str:
    """Why an entry of ``chars`` characters is not reviewed — one sentence for every side that says it.

    The orchestrator says it without staging the body (it never reads one this big), and the host
    worker says it of an item it is handed anyway; a reader of the request must not be able to tell
    which of them did.
    """
    return (
        f"the entry is {chars:,} characters; one review reads an entry of at most "
        f"{ENTRY_MAX_CHARS:,} whole, and a part of an entry is not its claim"
    )

#: Where the reviewer's ai-council tools come from in its MCP config, and the tools it is given.
MCP_SERVER: Final = "ai-council"
#: Read-only by construction: each is marked ``ReadOnly`` in ``mcp_tool_profiles.yml`` and reaches
#: the gateway only by GET or a declared reading POST — a gate derives both from the tools'
#: source. They are what the reviewer SEES; what holds it to reading is the gateway refusing its
#: token every write (R-KR-40).
KNOWLEDGE_REVIEW_MCP_TOOLS: Final = (
    "list_knowledge", "get_knowledge", "brief_me_on", "why_was_chosen",
    "explore_entity", "find_usages", "get_dependency_graph", "search_code", "grep_code",
    "list_conventions", "check_conventions_before_editing",
    # The TRACKER, granted 2026-10-18 by the tree owner. Measured need: over the newest 100 rows
    # of the Agent impediments page, 32 refusals for `find_tickets_for` and 16 for `get_ticket` —
    # the reviewer wanted the ticket an entry speaks of, and was refused two dozen times a day.
    # Reading a ticket is CONTEXT, never evidence: a ground is still looked up in the diff, the
    # entry, the other entry, this checkout or a related entry (R-KR-16, `_SOURCES_OF`), so an
    # answer resting on a ticket alone is refused exactly as before.
    "get_ticket", "find_tickets_for",
)
#: The checkout of the line it stands in — the only tools it has that are not Council's own.
#: Named here, and read off this tuple by the prompt (`what_the_reviewer_can_do`), so the two
#: cannot describe different surfaces.
KNOWLEDGE_REVIEW_BUILTIN_TOOLS: Final = ("Read", "Grep", "Glob")
KNOWLEDGE_REVIEW_ALLOWED_TOOLS: Final = ",".join((
    *KNOWLEDGE_REVIEW_BUILTIN_TOOLS,
    *(f"mcp__{MCP_SERVER}__{tool}" for tool in KNOWLEDGE_REVIEW_MCP_TOOLS),
))

#: The parts of the reviewer a probe can be answered by (KR-18): the short call's pair prompt and the
#: agent's code prompt — one per task kind, as the route sends it (`tier_of`, KR-65). A set carries the
#: fingerprint of each, so a change to one part can carry the answers of the probes no changed part
#: touched instead of asking the whole set again. The common `knowledge_review_prompt_identity` stays the
#: one a measurement is signed with — these are beside it, never instead of it.
PROMPT_PART_SHORT_PAIR: Final = "short_pair"
PROMPT_PART_AGENT: Final = "agent"
KNOWLEDGE_REVIEW_PROMPT_PARTS: Final = (PROMPT_PART_SHORT_PAIR, PROMPT_PART_AGENT)
#: The part a code task was answered by when the short call was asked about code (KR-8 until KR-65).
#: No prompt renders it any more, so no set carries its fingerprint: an answer recorded under it — a
#: worker older than KR-65 — is never carried into a new set (`_answered_by_unchanged_parts`).
PROMPT_PART_SHORT_CODE: Final = "short_code"


def answering_parts(task: str, tier: str) -> tuple[str, ...]:
    """The parts of what the reviewer is told (KR-18) that gave an answer to a task of ``task`` kind on
    ``tier`` — what graph-service records on it (`answered_by_part`) and a later set compares.

    A pair is the short call's pair prompt. A code task answered by the agent is the agent's prompt alone:
    since KR-65 it reaches the agent without passing the short call. A code task answered by the short
    call came from a worker older than KR-65 and names `PROMPT_PART_SHORT_CODE`, which no set
    fingerprints. What it cannot tell: an older worker's escalated answer also says `agent` here, though
    the short call saw it first — it is signed with the older prompt identity, and the agent part moved
    with KR-65, so it is never carried either. An answer that names no tier names no part.
    """
    if task == KNOWLEDGE_REVIEW_TASK_PAIR:
        return (PROMPT_PART_SHORT_PAIR,)
    if tier == TIER_AGENT:
        return (PROMPT_PART_AGENT,)
    if tier == TIER_SHORT:
        return (PROMPT_PART_SHORT_CODE,)
    return ()

#: The old base (KC-3.1, R-KR-07) — `claim_reviews.REASON_OLD_BASE`: an entry no review has given a
#: verdict, checked against the code as it is. Its code task carries no diff: nothing changed under it.
REASON_OLD_BASE: Final = "old_base"

def is_old_base(reasons: Iterable[str]) -> bool:
    """A code task of the old base alone — no change of code or text is what it is about, so no diff
    is staged for it and the reviewer is told nobody checked it (KC-3.1)."""
    return set(reasons) == {REASON_OLD_BASE}


#: Why a task was set, in the reviewer's words — `claim_reviews.REASON_*`.
_REASON_WORDS: Final = {
    "code_changed": "the code it was checked on changed on this line",
    "borrowed_code_differs": "this line has other code than the code it was checked on",
    "code_caught_up": (
        "it was found to differ from code older than itself, and this line now has code at least "
        "as new as the entry"
    ),
    "similar_entry": "a newer entry resembles another entry of this line",
    REASON_REVISION_CONFLICT: CONFLICT_WORDS,
    "work_not_landed": (
        "it was written over work its author had not committed at the time, and seven days later that "
        "work has not reached this line — say whether it holds at the code of this checkout"
    ),
    REASON_OLD_BASE: (
        "nobody has checked this entry against the code yet, and agents are handed it — say whether "
        "it holds at the code of this checkout"
    ),
    # Never shown to the reviewer as such: the lease asks this task in the old base's form, whose
    # words are true of it (`claim_review_queue.asks_whole`, KC-2.35). Here for the request's journal.
    "change_checked_only": (
        "only a change to its code was ever checked, never the entry itself — say whether it holds "
        "at the code of this checkout"
    ),
}

KNOWLEDGE_REVIEW_INSTRUCTION: Final = """\
You check entries of a project's knowledge base. Each task below asks ONE question about one entry \
and gives you the evidence for it. Answer that question — not whether everything the entry says is \
true.

There are two kinds of task.

CODE TASK — the entry is checked against the code of this line. Either the code it speaks of \
changed on this line, and you are given the diff of what changed, from the commit the entry was last \
checked on to the commit of this checkout; or nobody has checked the entry against code yet, and \
there is no diff — read the code it speaks of at this checkout. The question is the same: does what \
the entry says still hold at the code of this checkout? Answer `still_holds`:
- "yes": the entry is still true of the code.
- "no": the code does not do what the entry says — a change made it untrue, or it no longer \
matches the code as it is. Say in `what` what the code does now or what is missing, and in \
`divergence` whether the entry promises something the code does not do ("promised_not_done") or the \
code does the opposite ("direct_contradiction"). MORE code than the entry mentions is NOT "no": an \
entry that describes part of a module stays true when the module grows.
- "not_checkable": code can neither confirm nor refute it (a measurement, a plan, a reason).
Also give the entry's `kind`: "code_description" (what code does or how it is built), "decision" (a \
choice or a rule — what should be) or "measurement" (a number or an observation with its date). For \
a decision, "no" records that the code departs from the decision; the decision itself stands.

PAIR TASK — a newer entry resembles another entry of this line. The question: what is the newer \
entry to the other one? Answer `relation`:
- "replaces": the newer entry supersedes the other — it corrects it, withdraws it or restates it — \
so the other no longer says how things are. A duplicate replaces the older of the two.
- "replaced_by": the other entry supersedes the newer one.
- "disputes": they contradict each other, and neither supersedes the other.
- "alongside": they speak of different things, agree, or complement each other.
Say in `what` what differs between them; leave it empty only for "alongside".

Fill only the fields of the task's own kind; leave the others empty.

You stand in a checkout of this line: Read, Grep and Glob read it, and the ai-council tools read the \
graph and the knowledge base of this line, in any language. Use them to understand the evidence — \
follow what a changed function calls, read an entry the text refers to — but answer only the \
task's question.

GROUNDS: quote, verbatim, the words your answer rests on. Each ground names where it is: source \
"diff" (the diff of a code task; ref empty), "entry" (the entry the task is about; ref empty), \
"other_entry" (the other entry of a pair task; ref empty), "code" (ref: the file's path in this \
checkout; a line suffix is allowed) or "related_entry" (ref: that entry's address). Copy the words \
exactly — only whitespace may differ, and a line of the diff may be quoted with or without its \
leading "+", "-" or space: each quote is looked up in its source, one that is not there is sent \
back to you, and an answer without a ground is refused.

If you cannot answer a task — its code is not in this checkout, the entry is not a claim at all — \
answer outcome "could_not_review" with the reason. Do not guess.

A search tool that fails, or comes back empty where you then find the data another way, goes into \
search_failures: that is a defect of the tool, and reporting it is how it gets fixed.

You may read and you may search; you cannot change anything. What you answer marks the entry for \
its readers and never changes its text. Answer with the structured object only — one verdict per \
task, by the task's number."""


KNOWLEDGE_REVIEW_SHORT_INSTRUCTION: Final = """\
You check entries of a project's knowledge base. Each task below asks ONE question about one entry \
and gives you the evidence for it. Answer that question — not whether everything the entry says is \
true.

You have no tools and no checkout: what is below is everything you get. Nothing can be looked up, \
followed or searched for.

There are two kinds of task.

CODE TASK — the entry is checked against the code of this line. Either the code it speaks of \
changed on this line, and you are given the diff of what changed, from the commit the entry was last \
checked on to the commit of this line; or nobody has checked the entry against code yet, and there \
is no diff. Below the diff you are given the CURRENT bodies of the code the entry's position was \
checked on, each with its file and its lines. The question is the same: does what the entry says \
still hold at the code of this line?

Those bodies are the ONLY code you have. Before answering, name what the entry's claim turns on. If \
that is anything you were not given — a function called from the bodies, a field or a constant \
defined elsewhere, a value another module sets, a file that is not here — then you cannot settle it \
from what you hold, however clear the caller looks: answer outcome "escalate" and say in the reason \
what you would have had to read. Reading the code that CALLS the thing an entry is about is not \
reading the thing itself. Answer `still_holds`:
- "yes": the entry is still true of the code.
- "no": the code does not do what the entry says — a change made it untrue, or it no longer \
matches the code as it is. Say in `what` what the code does now or what is missing, and in \
`divergence` whether the entry promises something the code does not do ("promised_not_done") or the \
code does the opposite ("direct_contradiction"). MORE code than the entry mentions is NOT "no": an \
entry that describes part of a module stays true when the module grows.
- "not_checkable": code can neither confirm nor refute it (a measurement, a plan, a reason).
Also give the entry's `kind`: "code_description" (what code does or how it is built), "decision" (a \
choice or a rule — what should be) or "measurement" (a number or an observation with its date). For \
a decision, "no" records that the code departs from the decision; the decision itself stands.

PAIR TASK — a newer entry resembles another entry of this line. The question: what is the newer \
entry to the other one? Answer `relation`:
- "replaces": the newer entry supersedes the other — it corrects it, withdraws it or restates it — \
so the other no longer says how things are. A duplicate replaces the older of the two.
- "replaced_by": the other entry supersedes the newer one.
- "disputes": they contradict each other, and neither supersedes the other.
- "alongside": they speak of different things, agree, or complement each other.
Say in `what` what differs between them; leave it empty only for "alongside".

Fill only the fields of the task's own kind; leave the others empty.

GROUNDS: quote, verbatim, the words your answer rests on. Each ground names where it is: source \
"diff" (the diff of a code task; ref empty), "entry" (the entry the task is about; ref empty), \
"other_entry" (the other entry of a pair task; ref empty) or "code" (ref: the file path printed \
above the body you quote; quote the printed text). Copy the words exactly — only whitespace may \
differ, and a line of the diff may be quoted with or without its leading "+", "-" or space: each \
quote is looked up in its source, one that is not there is sent back to you, and an answer without \
a ground is refused.

If the material does not settle the question — the entry speaks of code you were not shown, or you \
would need to follow a call — answer outcome "escalate" with the reason: a code task is then handed \
to a reviewer with the checkout and the tools. A pair task is never escalated: answer it from the \
two texts or could_not_review.

If a task cannot be answered at all — the entry is not a claim about anything checkable — answer \
outcome "could_not_review" with the reason. Do not guess.

What you answer marks the entry for its readers and never changes its text. Answer with the \
structured object only — one verdict per task, by the task's number."""


#: A code ground's line suffix: ``path:12``, ``path:12-30``, ``path#L12``, ``path#L12-L30``.
_LINE_SUFFIX: Final = re.compile(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)$")
#: The marker a diff line opens with: added, removed, or context.
_DIFF_MARKER: Final = re.compile(r"^[+\- ]", re.MULTILINE)
#: The sources written in markdown — entries. Their code spans and emphasis are format, not words.
_PROSE_SOURCES: Final = frozenset({"entry", "other_entry", "related_entry"})
#: Markdown a reviewer drops when it quotes an entry: code spans and emphasis.
_MARKDOWN: Final = re.compile(r"`|\*\*|__")
#: A comment's marker at the start of a code line — ``#``, ``//``, a block comment's ``*``, ``--`` —
#: which a reviewer quoting a wrapped comment drops on its lines. A marker in a line's middle stays.
_COMMENT_MARKER: Final = re.compile(r"^[ \t]*(?:#+|//+|\*(?!/)|--)[ \t]?", re.MULTILINE)


def quote_found(quote: str, text: str) -> bool:
    """The quote occurs in ``text`` word for word, each run of whitespace on either side read as one
    space (R-KR-16).

    Whitespace is the one thing this forgives: a model re-wraps a quoted line or drops its
    indentation, and neither changes what it quotes. What a source's FORMAT adds — an entry's
    markdown, a comment's markers — is `ground_found`'s to forgive, per source. A changed quote mark
    or an ellipsis standing for an elided middle is never forgiven — a ground that only resembles its
    source is the ground the check exists to refuse. An empty quote grounds nothing.
    """
    wanted = " ".join(quote.split())
    return bool(wanted) and wanted in " ".join(text.split())


def diff_content(diff: str) -> str:
    """``diff`` with the marker each of its lines opens with taken off — what the code says, as the
    reviewer reads it when it quotes a changed line without its ``+``."""
    return _DIFF_MARKER.sub("", diff)


def ground_found(source: str, quote: str, text: str) -> bool:
    """`quote_found` as the source reads, with what the source's FORMAT adds forgiven and its words
    not (R-KR-16).

    - An entry (markdown): matched as written, and with code spans and emphasis (`` ` ``, ``**``,
      ``__``) taken out of both sides.
    - Code: matched as written, without a comment's markers at line starts, and with backticks taken
      out of both sides — a docstring's markup. ``**`` and ``__`` are code (``**kwargs``,
      ``__init__``) and stay.
    - A diff: as code, and also without the marker each line opens with.

    Measured 2026-10-12 on every refused quote then in the graph — 30 judged, none found word for
    word: 11 were an entry's words with its markdown dropped, 6 a wrapped code comment with its
    markers dropped, 13 not there. The comment rule adds no single-line case that was refused —
    ``x = 1`` already occurs inside ``# x = 1`` — it lets a multi-line comment be quoted as prose.

    What it still refuses: an elision (``...`` or a skipped line), a paraphrase, a changed word,
    quote mark, dash or arrow — the source's words, not its format.
    """
    if source in _PROSE_SOURCES:
        return quote_found(quote, text) or quote_found(_MARKDOWN.sub("", quote), _MARKDOWN.sub("", text))
    return any(quote_found(asked, seen) for asked, seen in _code_readings(quote, text, diff=source == "diff"))


def _code_readings(quote: str, text: str, *, diff: bool) -> Iterator[tuple[str, str]]:
    """Each way code (or a diff) is read for a quote, as ``(quote, text)`` — `ground_found`'s one rule.

    Every reading only takes characters out of a line and never a line break, so a line of a reading
    is the same line of ``text``: what `ground_line` counts on.
    """
    for body in (text, diff_content(text)) if diff else (text,):
        for seen in (body, _COMMENT_MARKER.sub("", body)):
            yield quote, seen
            yield quote.replace("`", ""), seen.replace("`", "")


def _lines_of(quote: str, text: str) -> tuple[int, int] | None:
    """The 1-based lines of ``text`` on which `quote_found` first finds ``quote`` begin and end — None
    when it does not."""
    wanted = " ".join(quote.split())
    words = list(re.finditer(r"\S+", text))
    if not wanted or not words:
        return None
    joined, starts = "", []
    for word in words:
        if joined:
            joined += " "
            starts.append(word.start())
        joined += word.group()
        starts.extend(range(word.start(), word.end()))
    at = joined.find(wanted)
    if at < 0:
        return None
    return text.count("\n", 0, starts[at]) + 1, text.count("\n", 0, starts[at + len(wanted) - 1]) + 1


def _quote_lines(quote: str, text: str, *, diff: bool) -> tuple[int, int] | None:
    """The lines a quote spans where `ground_found`'s rule finds it first — None exactly when it does
    not find it. Each reading keeps every line break, so its lines are ``text``'s."""
    spans = [span for asked, seen in _code_readings(quote, text, diff=diff) if (span := _lines_of(asked, seen))]
    return min(spans) if spans else None


def ground_line(quote: str, text: str, *, diff: bool = False) -> int | None:
    """The 1-based line of ``text`` on which ``quote`` begins, by `ground_found`'s rule for code (a
    diff with ``diff``) — None exactly when that rule does not find it (KR-13).

    The first place wins: a quote the text holds twice lies, for this answer, where it occurs first.
    The worker records it on a ground it accepted, so graph-service can name the symbol the quote lies
    in; it is a place in THIS ``text`` — a file of the checkout, a body shown to the short call, a diff.
    """
    span = _quote_lines(quote, text, diff=diff)
    return span[0] if span else None


#: The headers of a code task's diff, as the orchestrator stages it (`evidence_text`): a file's two
#: header lines, then one line per hunk naming where its new side starts.
_DIFF_FILE_OLD: Final = re.compile(r"^--- (.+) at [0-9a-f]+$")
_DIFF_FILE_NEW: Final = re.compile(r"^\+\+\+ (.+) at [0-9a-f]+$")
_DIFF_HUNK: Final = re.compile(r"^@@ \+(\d+) @@$")


def _file_headers(rows: Sequence[str]) -> dict[int, str]:
    """The file headers of a code task's diff — both lines of each, by index, with the file they name.

    A header is recognised only where it stands, right before a hunk's ``@@`` line: a removed line can
    read ``--- … at abc`` too, but no line of a hunk opens with ``@``.
    """
    headers: dict[int, str] = {}
    for at in range(2, len(rows)):
        old, new = _DIFF_FILE_OLD.match(rows[at - 2]), _DIFF_FILE_NEW.match(rows[at - 1])
        if old and new and _DIFF_HUNK.match(rows[at]):
            headers[at - 2] = headers[at - 1] = new.group(1)
    return headers


def _new_side(diff: str) -> list[tuple[str, int] | None]:
    """Per line of a code task's diff, the file and line it is on the line's commit — None for a header
    and for a removed line, which lies nowhere on that commit."""
    rows = diff.split("\n")
    headers = _file_headers(rows)
    places: list[tuple[str, int] | None] = []
    path, line = "", 0
    for at, row in enumerate(rows):
        hunk = _DIFF_HUNK.match(row)
        if at in headers:
            path = headers[at]
        elif hunk:
            line = int(hunk.group(1))
        elif path and row[:1] in ("+", " "):
            places.append((path, line))
            line += 1
            continue
        places.append(None)
    return places


def diff_place(quote: str, diff: str) -> tuple[str, int] | None:
    """Where a quote of a code task's diff lies on the line's commit: its file (relative to the
    repository, as the diff names it) and the line there of the first of its diff lines that is on
    that commit — an added or a context line (KR-13).

    A quote of the change itself — a removed line and the line that replaced it — lies on its new
    side: measured on the first live day, 2026-10-22, a verdict quoted ``-        on vm`` /
    ``+        on a VM`` and, placed by its first line, got no place at all. None when `ground_found`
    would not find it in the diff, and when every line it spans is removed or a header — words that
    are not in the line's code lie in no symbol there.
    """
    span = _quote_lines(quote, diff, diff=True)
    if span is None:
        return None
    return next((place for place in _new_side(diff)[span[0] - 1:span[1]] if place), None)


def code_ref_path(ref: str) -> str:
    """The file a ``code`` ground names: its ref without a line suffix or a leading ``./`` or ``/``.

    A parent step (``..``) is kept: refusing a path outside the checkout belongs to the reader, which
    knows where the checkout is.
    """
    return _LINE_SUFFIX.sub("", ref.strip()).removeprefix("./").lstrip("/")


#: The sources whose quotes are code, and so lie on lines of the line's commit (KR-13).
PLACED_SOURCES: Final = ("code", "diff")
#: What the worker writes on such a ground of an accepted verdict (KR-13): the file the quote lies in,
#: relative to the checkout, and the 1-based line it begins on there. Not the model's words — the
#: answer's schema has neither — but the worker's finding, made by the search that found the quote.
GROUND_FILE: Final = "file"
GROUND_LINE: Final = "line"


def ground_place(ground: object) -> tuple[str, int] | None:
    """Where a code or diff ground lies, as the worker recorded it — None for any other source, and
    for a ground that carries no place: written before KR-13, or quoting words on no line of the
    line's commit (a removed line of a diff)."""
    if not isinstance(ground, Mapping) or ground.get("source") not in PLACED_SOURCES:
        return None
    file, line = ground.get(GROUND_FILE), ground.get(GROUND_LINE)
    if not isinstance(file, str) or not file or isinstance(line, bool) or not isinstance(line, int) or line < 1:
        return None
    return file, line


def placed_grounds(
    verdict: Mapping[str, Any], place: Callable[[Mapping[str, Any]], tuple[str, int] | None],
) -> dict[str, Any]:
    """``verdict`` with each ground ``place`` finds a place for marked with it (`GROUND_FILE`,
    `GROUND_LINE`); every other ground, and every other key, as the reviewer wrote it."""
    grounds = []
    for ground in verdict.get("grounds") or []:
        found = place(ground) if isinstance(ground, Mapping) else None
        grounds.append({**ground, GROUND_FILE: found[0], GROUND_LINE: found[1]} if found else ground)
    return {**verdict, "grounds": grounds}


@dataclass(frozen=True)
class UnfoundGround:
    """A ground of a verdict that was not found word for word in its source (R-KR-16).

    ``source`` and ``ref`` are as the reviewer named them, ``quote`` as it wrote it, and ``why``
    says what the check found instead — the file is not in the checkout, the entry cannot be read,
    or the words are not there.
    """

    source: str
    ref: str
    quote: str
    why: str
    #: The source could not be read by Council's own instrument (a gateway that failed, a file that
    #: could not be opened) — not the reviewer's doing. False: the words are not there, or the
    #: reviewer named a source that does not exist.
    ours: bool = False


@dataclass(frozen=True)
class GroundSource:
    """The text a ground is judged against — or, ``text`` None, why there is none to judge it by.

    ``ours`` says whose that "none" is: True when Council's own instrument could not read a source
    that may well exist (the gateway failed, a file could not be opened, the task's texts were not
    staged); False when the reviewer named something that is not there.
    """

    text: str | None
    why: str = ""
    ours: bool = False


#: Reads a ground's source for ONE task, ``(source, ref) -> GroundSource``. The host worker supplies
#: it: it holds the checkout, the task's texts, and reads a related entry through the gateway.
GroundReader = Callable[[str, str], Awaitable[GroundSource]]


def _named(source: str, ref: str) -> str:
    return {
        "diff": "the diff of the task",
        "entry": "the entry the task is about",
        "other_entry": "the other entry of the task",
        "code": f"the code at {ref!r}",
    }.get(source, f"the entry {ref!r}")


async def unfound_grounds(verdict: Mapping[str, Any], read: GroundReader) -> list[UnfoundGround]:
    """The grounds of ``verdict`` that are not in their sources word for word, each with why.

    A ground with an empty quote is not a ground and is not read: `read_answer` refuses a verdict
    that has no non-empty quote at all, except a pair answered `alongside`, which marks nothing (KR-58).
    """
    missing: list[UnfoundGround] = []
    for ground in verdict.get("grounds") or []:
        if not isinstance(ground, Mapping):
            continue
        quote = str(ground.get("quote") or "")
        if not quote.strip():
            continue
        source, ref = str(ground.get("source") or ""), str(ground.get("ref") or "")
        found = await read(source, ref)
        if found.text is None:
            missing.append(UnfoundGround(source=source, ref=ref, quote=quote, why=found.why, ours=found.ours))
        elif not ground_found(source, quote, found.text):
            missing.append(UnfoundGround(
                source=source, ref=ref, quote=quote,
                why=f"the quote is not in {_named(source, ref)} word for word",
            ))
    return missing


def ungrounded_failure_kind(grounds: Sequence[UnfoundGround]) -> str:
    """Whose failure a verdict not accepted for its grounds is: the instrument's when any of its
    sources could not be read by Council itself, else the reviewer's."""
    return FAILED_BY_INSTRUMENT if any(g.ours for g in grounds) else FAILED_BY_REVIEWER


def ungrounded_problem(grounds: Sequence[UnfoundGround]) -> str:
    """Why a verdict is not accepted when its grounds were not found — every unfound quote named.

    One sentence for the correction the reviewer is sent and for the cause the request is failed
    with, so the person reading the queue sees what the reviewer was told.
    """
    named = "; ".join(f"{_named(g.source, g.ref)}: {g.quote[:300]!r} — {g.why}" for g in grounds)
    return (
        "its grounds are not in their sources word for word — quote exactly: one ground is one "
        "continuous piece of its source, never pieces joined with '...' or '(...)' and never retold; "
        "whitespace, an entry's markdown and a comment's markers may differ, nothing else. Rest the "
        f"answer on words that are there: {named}"
    )


def _closed(*values: str) -> dict[str, Any]:
    """A schema string limited to ``values``."""
    return {"type": "string", "enum": list(values)}


def _closed_object(properties: dict[str, Any]) -> dict[str, Any]:
    """A schema object that requires every one of ``properties`` and allows nothing else."""
    return {
        "type": "object", "additionalProperties": False,
        "required": list(properties), "properties": properties,
    }


def _verdict_schema(tier: str) -> dict[str, Any]:
    """One verdict of the answer, with the closed sets ``tier`` may use (`knowledge_review_output_schema`)."""
    outcomes = (*TASK_OUTCOMES, OUTCOME_ESCALATE) if tier == TIER_SHORT else TASK_OUTCOMES
    ground_sources = sorted(
        set(sources_of(KNOWLEDGE_REVIEW_TASK_CODE, tier)) | set(sources_of(KNOWLEDGE_REVIEW_TASK_PAIR, tier)),
        key=GROUND_SOURCES.index,
    )
    return _closed_object({
        "task": {"type": "string"},
        "outcome": _closed(*outcomes),
        "reason": {"type": "string"},
        "kind": _closed("", *CLAIM_KINDS),
        "still_holds": _closed("", *STILL_HOLDS),
        "divergence": _closed("", *DIVERGENCES),
        "relation": _closed("", *PAIR_RELATIONS),
        "what": {"type": "string", "maxLength": MARK_WORDS_LIMIT},
        "grounds": {"type": "array", "items": _closed_object({
            "source": _closed(*ground_sources),
            "ref": {"type": "string"},
            "quote": {"type": "string"},
        })},
        "checked_symbols": {"type": "array", "items": {"type": "string"}},
    })


def knowledge_review_output_schema(tier: str = TIER_AGENT) -> dict[str, Any]:
    """The JSON Schema of the answer (``claude -p --json-schema``, ADR-138).

    Every field is required and closed sets are enums, so the CLI refuses a malformed object
    before this side reads it. Fields of the other task kind are still present — empty — because a
    schema that varied by kind would let a code answer omit its grounds; `read_answer` judges what
    each kind must fill.

    The SHORT CALL's schema differs in exactly two closed sets, and both follow from having no tools
    (KR-8): it may answer `OUTCOME_ESCALATE`, and `related_entry` is not a source its grounds may
    name (`sources_of`). The agent's schema is unchanged, so a measurement made of it still
    describes it.
    """
    return _closed_object({
        ANSWER_KEY: {"type": "array", "items": _verdict_schema(tier)},
        SEARCH_FAILURES_KEY: {"type": "array", "items": _closed_object({
            "tool": {"type": "string"},
            "query": {"type": "string"},
            "why": {"type": "string"},
        })},
    })


@dataclass(frozen=True)
class TaskMaterial:
    """The texts of one task, read from the run's material directory: the entry's body, the other
    entry's body of a pair task, and the diff of a code task ("" — none was staged).

    The code of a code task is not here: the agent it is asked of stands in the line's checkout and
    opens the files itself (KR-65).
    """

    body: str
    other_body: str = ""
    diff: str = ""


def _symbol_line(symbol: KnowledgeReviewSymbol) -> str:
    place = symbol.file_path or "(no file)"
    if symbol.start_line:
        place += f":{symbol.start_line}-{symbol.end_line or symbol.start_line}"
    state = "gone from this line" if not symbol.present else "its code changed"
    return f"  - {symbol.kind or 'entity'} `{symbol.name or symbol.identity}` — {place} ({state})"


def _entry_line(label: str, item: KnowledgeReviewItem, *, other: bool = False) -> str:
    title, fqn, kind, written, status = (item.other_entry_title, item.other_entry_fqn, item.other_entry_type,
        item.other_written_at, item.other_entry_program_status) if other else (
        item.entry_title, item.entry_fqn, item.entry_type, item.entry_written_at, item.entry_program_status)
    written = f", written {written[:10]}" if written else ""
    return f"{label}: «{title}» — address {fqn} (type {kind or 'unknown'}{written}{program_words(status)})"


def _code_block(number: int, item: KnowledgeReviewItem, material: TaskMaterial) -> list[str]:
    reasons = "; ".join(_REASON_WORDS.get(r, r) for r in item.reasons) or "its code changed"
    old_base = is_old_base(item.reasons)
    lines = [
        f"## Task {number} — code task",
        _entry_line("Entry", item),
        f"Asked because: {reasons}.",
        "Nobody has checked it against code before; this checkout is the line now." if old_base
        else f"Last checked at commit {item.from_commit or 'unknown'}; this checkout is the line now.",
    ]
    changed = [s for s in item.symbols if s.changed]
    if changed:
        lines.append("What changed:")
        lines.extend(_symbol_line(symbol) for symbol in changed)
    unchanged = [s.name or s.identity for s in item.symbols if not s.changed]
    hidden = item.symbols_total - len(item.symbols)
    if unchanged or hidden > 0:
        named = ", ".join(f"`{name}`" for name in unchanged)
        more = f" … and {hidden} more — find them with the tools" if hidden > 0 else ""
        bound = "Bound to" if old_base else "Also bound to, unchanged"
        lines.append(f"{bound}: {named or '(none listed)'}{more}")
    if item.affected_patterns:
        # A pattern, not a path. `affected_patterns` are matched against ENTITY FQNs, which carry
        # the repository right after the kind (`file/keycloak/services/...`), so a repository name
        # as the first segment is correct and a checkout does not contain it. Named here because
        # the reviewer opened exactly these as paths and reported the checkout as broken 16 times
        # (Agent impediments, 2026-10-16).
        lines.append(
            "Anchors written by its author (patterns matched against entity names, not paths — a "
            f"repository name may be their first segment): {', '.join(item.affected_patterns)}",
        )
    if item.evidence_note:
        lines.append(f"About the diff: {item.evidence_note}")
    lines += ["", "<diff>", material.diff or "(no diff — see above)", "</diff>"]
    lines += ["", "<entry>", material.body, "</entry>"]
    return lines


def _pair_block(number: int, item: KnowledgeReviewItem, material: TaskMaterial) -> list[str]:
    head = conflict_head(number, item, _entry_line) or [
        f"## Task {number} — pair task",
        _entry_line("Newer entry", item),
        _entry_line("Other entry", item, other=True),
        f"Asked because: {_REASON_WORDS['similar_entry']}.",
    ]
    return [*head, "", "<entry>", material.body, "</entry>", "", "<other_entry>", material.other_body, "</other_entry>"]


def what_the_reviewer_can_do(job: KnowledgeReviewInput) -> list[str]:
    """The project it reviews and the tools it has — said, rather than discovered by refusal.

    The reviewer's token is the PROJECT OWNER'S identity (R-KR-40), so it can see every project
    that owner can; and its prompt named none of them. Measured on the Agent impediments journal
    of the live install, 2026-10-16, over the newest 100 rows of that page: 22 were
    ``list_knowledge``/``grep_code`` answering "No project specified" with every project of the
    owner's company, 43 were refusals of tools this job never grants (32 a ticket tool, 5 a
    shell), and 16 were an anchor opened as a path. The model was not wrong to try: it had been
    told "the ai-council tools" and nothing about which project, which tools, or that there is no
    shell. Every refusal costs a full re-ask of the model — the most expensive thing this job
    does — which is what this block is for.

    The names are read OFF the allowlist the runner grants, never restated here: adding a tool to
    the job cannot leave the prompt describing the previous surface.

    A job without a project says nothing about one — the prompt's fingerprint
    (`knowledge_review_prompt_identity`) renders this with no project, and inventing one there
    would make the fingerprint describe a prompt nobody is ever sent.
    """
    lines = []
    if job.project_id:
        lines.append(
            f"# Your project: `{job.project_id}` — pass it as `project` to every ai-council tool. "
            "None of them can work out which project this is on its own, and the one that refuses "
            "answers with every project its owner can reach.",
        )
    lines.append(_tools_line())
    # The negative half is DERIVED as well, and this line is the reason: it said "no ticket tool"
    # until 2026-10-18, the day the tracker was granted — a sentence naming a missing tool goes
    # stale the moment that tool arrives, silently.
    lines.append(
        "# Nothing else is granted: a tool this list does not name is refused."
        + (
            " There is no shell here (no Bash, no git), so a command, a commit or a branch a task "
            "names is not something you can run."
            if "Bash" not in KNOWLEDGE_REVIEW_ALLOWED_TOOLS
            else ""
        )
        + " Say what you could not check instead of reaching for a tool that is not listed.",
    )
    return lines


def _tools_line() -> str:
    """The tools, named as the CLI calls them — read off the allowlist the runner grants.

    An ai-council tool is ``mcp__ai-council__<name>`` to the CLI, and with a long MCP tool list the
    CLI defers them: the model sees them only after ``ToolSearch`` loads them. Told the bare names,
    reviewers called ``search_code`` bare and were refused "No such tool available" — 10 calls in 4
    of 1 339 review transcripts in the week to 2026-10-23, one trying four times before it found
    ``ToolSearch``. So the line gives the callable names and the one query that loads them all.

    It leans on the vendor, not on our allowlist: ``ToolSearch`` is in no ``--allowedTools`` and the
    CLI does not gate it — 78 of 78 calls in those review transcripts were answered, none refused
    (claude 2.1.309). A CLI that starts gating it turns this sentence into an instruction to call a
    tool the reviewer does not have; the refusal would show on System Health as ``refused_tools``.
    """
    builtins = ", ".join(f"`{name}`" for name in KNOWLEDGE_REVIEW_BUILTIN_TOOLS)
    council = [name for name in KNOWLEDGE_REVIEW_ALLOWED_TOOLS.split(",") if name.startswith("mcp__")]
    return (
        f"# Your tools: {builtins} on this checkout, and the ai-council ones "
        + ", ".join(f"`{name}`" for name in council)
        + ". The ai-council tools may not be loaded yet: if one is missing, load them first with "
        + f'`ToolSearch("select:{",".join(council)}")` — they are there, under exactly these names.'
    )


def knowledge_review_prompt(job: KnowledgeReviewInput, material: Mapping[str, TaskMaterial]) -> str:
    """The reviewer's prompt: the instruction, the line, and every task with its evidence.

    ``material`` maps an item's ``request_fqn`` to its texts; an item without them is not asked
    about — the caller says why for it instead. Tasks are numbered in the order of ``job.items``
    among those asked, and the answer names each by that number (`task_numbers`).
    """
    asked = [item for item in job.items if item.request_fqn in material]
    language = job.language or "English"
    header = [
        KNOWLEDGE_REVIEW_INSTRUCTION,
        "",
        f"Write `what` and `reason` in {language}.",
        "",
        *what_the_reviewer_can_do(job),
        f"# The line: branch `{job.branch}` at commit {job.commit or 'unknown'} — your working "
        f"directory is its checkout.",
        f"# {len(asked)} task{'' if len(asked) == 1 else 's'}. Answer every one, by its number.",
    ]
    blocks = []
    for number, item in enumerate(asked, start=1):
        block = (
            _pair_block(number, item, material[item.request_fqn])
            if item.task == KNOWLEDGE_REVIEW_TASK_PAIR
            else _code_block(number, item, material[item.request_fqn])
        )
        blocks.append("\n".join(block))
    return "\n".join(header) + "\n\n" + "\n\n".join(blocks)


def knowledge_review_short_prompt(
    job: KnowledgeReviewInput, material: Mapping[str, TaskMaterial],
) -> str:
    """The SHORT CALL's prompt (KR-8, `TIER_SHORT`): the pair tasks of a run over their two texts.

    What it does NOT carry, and the difference is the whole point: nothing about the project, the
    tools or the checkout (`what_the_reviewer_can_do`) — this tier has none of them, and telling it
    about a surface it cannot reach is how a refusal becomes a full re-ask of the model. Nor a code
    task: since KR-65 the agent is asked about those (`tier_of`), and this prompt has no block to
    render one in — one handed to it raises rather than reaching the model without its code.

    Tasks are numbered in the order of ``job.items`` among those with material, exactly as
    `knowledge_review_prompt` numbers them, and the answer names each by that number
    (`task_numbers`).
    """
    asked = [item for item in job.items if item.request_fqn in material]
    code = [item.request_fqn for item in asked if item.task != KNOWLEDGE_REVIEW_TASK_PAIR]
    if code:
        msg = f"the short call answers pair tasks only (KR-65); asked about code tasks {code}"
        raise ValueError(msg)
    language = job.language or "English"
    header = [
        KNOWLEDGE_REVIEW_SHORT_INSTRUCTION,
        "",
        f"Write `what` and `reason` in {language}.",
        "",
        f"# The line: branch `{job.branch}` at commit {job.commit or 'unknown'}.",
        f"# {len(asked)} task{'' if len(asked) == 1 else 's'}. Answer every one, by its number.",
    ]
    blocks = [
        "\n".join(_pair_block(number, item, material[item.request_fqn]))
        for number, item in enumerate(asked, start=1)
    ]
    return "\n".join(header) + "\n\n" + "\n\n".join(blocks)


def task_numbers(items: Sequence[KnowledgeReviewItem]) -> dict[str, KnowledgeReviewItem]:
    """The number each asked item answers under, as `knowledge_review_prompt` numbers them."""
    return {str(number): item for number, item in enumerate(items, start=1)}


@dataclass(frozen=True)
class AnswerReading:
    """A reviewer's answer, read against the tasks it was asked.

    ``verdicts`` holds every ACCEPTED verdict by request; ``problems`` says what was wrong with the
    rest; ``missing`` names the requests with no accepted verdict. ``problem`` is what a correction
    is told — None when every task has an accepted verdict.
    """

    verdicts: Mapping[str, Mapping[str, Any]]
    problems: tuple[str, ...]
    missing: tuple[str, ...]
    search_failures: tuple[Mapping[str, str], ...]
    #: The task number of every request asked — the correction names tasks the way the prompt did.
    numbers: Mapping[str, str] = field(default_factory=dict)

    @property
    def problem(self) -> str | None:
        if not self.problems and not self.missing:
            return None
        parts = list(self.problems)
        if self.missing:
            named = [f"task {self.numbers.get(fqn, fqn)}" for fqn in self.missing]
            parts.append(
                "no accepted verdict for: " + ", ".join(named)
                + ' — answer every task, with its number alone in `task`: "1", not "Task 1"',
            )
        return "; ".join(parts)


def _code_problem(verdict: Mapping[str, Any], status: str = "") -> str:
    holds, kind = verdict.get("still_holds"), verdict.get("kind")
    what, divergence = str(verdict.get("what") or "").strip(), verdict.get("divergence")
    if verdict.get("relation"):
        return "a code task has no `relation` — that belongs to a pair task"
    if kind not in CLAIM_KINDS:
        return f"a code task names the entry's kind, one of {list(CLAIM_KINDS)}"
    if holds not in STILL_HOLDS:
        return f"a code task answers `still_holds` with one of {list(STILL_HOLDS)}"
    if kind == "measurement" and holds == OUTDATED:
        return "a measurement is not checked against code: answer `still_holds` \"not_checkable\""
    if holds == OUTDATED and divergence not in DIVERGENCES:
        return "an entry that no longer holds says whether it is promised_not_done or direct_contradiction"
    if holds != OUTDATED and divergence:
        return "a divergence belongs only to an entry that no longer holds"
    if holds == OUTDATED and not what:
        return "an entry that no longer holds says in `what` what the code does now or what is missing"
    # A plan is not outdated (ADR-236, decision 13): its "no" is refused whatever kind it was given.
    return plan_refusal(status, outdated=holds == OUTDATED)


def _pair_problem(verdict: Mapping[str, Any]) -> str:
    relation = verdict.get("relation")
    if verdict.get("kind") or verdict.get("still_holds") or verdict.get("divergence"):
        return "a pair task answers only `relation` and `what` — `kind`, `still_holds` and `divergence` stay empty"
    if relation not in PAIR_RELATIONS:
        return f"a pair task answers `relation` with one of {list(PAIR_RELATIONS)}"
    if relation != ALONGSIDE and not str(verdict.get("what") or "").strip():
        return f"a pair answered {relation!r} says in `what` what differs between the two"
    return ""


def _unreviewed_problem(verdict: Mapping[str, Any], tier: str) -> str:
    """Why an answer that reviewed nothing cannot be accepted, or "" — it must say why in `reason`."""
    outcome = verdict.get("outcome")
    if outcome == COULD_NOT_REVIEW or (outcome == OUTCOME_ESCALATE and tier == TIER_SHORT):
        # An escalated task carries no grounds and no verdict fields: it is the short call saying
        # the material does not settle it, and the reason is what the agent tier is told.
        return "" if str(verdict.get("reason") or "").strip() else (
            "a task that could not be answered must say why in `reason`"
        )
    allowed = (*TASK_OUTCOMES, OUTCOME_ESCALATE) if tier == TIER_SHORT else TASK_OUTCOMES
    return f"outcome must be one of {list(allowed)}"


def _grounds_problem(verdict: Mapping[str, Any], task: str, tier: str) -> str:
    """Why a reviewed verdict's grounds cannot carry it, or "": one verbatim quote at least (a pair
    answered `alongside` may give none), each from a source ``task`` at ``tier`` may name."""
    grounds = [g for g in verdict.get("grounds") or [] if isinstance(g, Mapping)]
    # KR-58: an `alongside` pair marks nothing, so it may rest on no quote; the prompts still ask for one.
    alongside = task == KNOWLEDGE_REVIEW_TASK_PAIR and verdict.get("relation") == ALONGSIDE
    if not alongside and not any(str(g.get("quote") or "").strip() for g in grounds):
        return "an answer rests on at least one verbatim quote in `grounds`"
    allowed = sources_of(task, tier)
    stray = sorted({str(g.get("source") or "") for g in grounds} - set(allowed))
    if stray:
        return f"a {task} task's grounds come from {list(allowed)}, not {stray}"
    return ""


def _verdict_problem(verdict: Mapping[str, Any], task: str, tier: str = TIER_AGENT, status: str = "") -> str:
    """Why a verdict cannot be accepted, or "" — what each outcome and each task kind must fill; ``status`` is
    the entry's program status (`program_status`), by which a plan's "no" is refused."""
    if verdict.get("outcome") != REVIEWED:
        return _unreviewed_problem(verdict, tier)
    if len(str(verdict.get("what") or "").strip()) > MARK_WORDS_LIMIT:
        return f"`what` is longer than {MARK_WORDS_LIMIT} characters"
    found = _pair_problem(verdict) if task == KNOWLEDGE_REVIEW_TASK_PAIR else _code_problem(verdict, status)
    return found or _grounds_problem(verdict, task, tier)


#: A task's number as a reviewer writes it: "1", or the prompt's own heading echoed back — "Task 1",
#: "task #1" — optionally followed by its own label after a dash or a colon: "Task 1 — pair: X vs Y".
#: Measured 2026-10-12: 15 requests lost their batch to "Task N" before this was read; 2026-10-22/23:
#: three short calls lost theirs to "Task N — <label>". A label that starts with a digit ("1 - 2",
#: "Task 1 — 2") is not one: it may be naming another task, so it stays refused.
_TASK_NUMBER: Final = re.compile(
    r"(?:task\s*)?#?\s*(\d+)(?:(?:\s*[—–:]\s*|\s+-\s+)[^\d\s].*)?", re.IGNORECASE,
)


def _task_number(written: str) -> str:
    """The number a verdict answers under: its digits when nothing but the word "task", a "#" or a
    label after a dash or a colon stands around them, else what was written — which no task's number
    matches."""
    found = _TASK_NUMBER.fullmatch(written.strip())
    return found.group(1) if found else written.strip()


def _search_failures(answer: Mapping[str, Any]) -> tuple[dict[str, str], ...]:
    """The searches a reviewer said failed it, each naming its tool (R-KR-12)."""
    return tuple(
        {"tool": str(f.get("tool") or ""), "query": str(f.get("query") or ""),
         "why": str(f.get("why") or "")}
        for f in answer.get(SEARCH_FAILURES_KEY) or []
        if isinstance(f, Mapping) and str(f.get("tool") or "").strip()
    )


def read_answer(
    value: object, items: Sequence[KnowledgeReviewItem], tier: str = TIER_AGENT,
) -> AnswerReading:
    """Read a reviewer's structured answer against the tasks it was asked, numbered as the prompt
    numbered them.

    ``tier`` decides the two things that differ between the two calls of one run (KR-8):
    `OUTCOME_ESCALATE` is an answer only from the short call, and only it is held to the narrower
    set of ground sources (`sources_of`).
    """
    answer = value if isinstance(value, Mapping) else {}
    by_number = task_numbers(items)
    accepted: dict[str, Mapping[str, Any]] = {}
    problems: list[str] = []
    for verdict in answer.get(ANSWER_KEY) or []:
        if not isinstance(verdict, Mapping):
            problems.append("a verdict is not an object")
            continue
        number = _task_number(str(verdict.get("task") or ""))
        item = by_number.get(number)
        if item is None:
            problems.append(f"task {number or '(no number)'} is not a task you were given")
            continue
        if item.request_fqn in accepted:
            problems.append(f"task {number} was answered twice")
            continue
        problem = _verdict_problem(verdict, item.task, tier, item.entry_program_status)
        if problem:
            problems.append(f"task {number}: {problem}")
            continue
        accepted[item.request_fqn] = verdict
    return AnswerReading(
        verdicts=accepted,
        problems=tuple(problems),
        missing=tuple(item.request_fqn for item in items if item.request_fqn not in accepted),
        search_failures=_search_failures(answer),
        numbers={item.request_fqn: number for number, item in by_number.items()},
    )


def without_ungrounded(
    reading: AnswerReading, unfound: Mapping[str, Sequence[UnfoundGround]],
) -> AnswerReading:
    """``reading`` with every verdict whose grounds were not found taken back out (R-KR-16).

    ``unfound`` is keyed by request. The same treatment as a verdict that rests on no ground at all
    (`_verdict_problem`): it is not accepted, its task joins the ones without an accepted verdict,
    and the problem names it — so the one correction asks for it again, and a task still ungrounded
    after it fails with the quotes named. A verdict that is not accepted carries no answer to its
    request, so nothing downstream can apply it: "not applied" holds by construction, not by every
    reader remembering a flag.
    """
    if not unfound:
        return reading
    numbers = reading.numbers
    return AnswerReading(
        verdicts={fqn: v for fqn, v in reading.verdicts.items() if fqn not in unfound},
        problems=(
            *reading.problems,
            *(f"task {numbers.get(fqn, fqn)}: {ungrounded_problem(grounds)}"
              for fqn, grounds in unfound.items()),
        ),
        missing=(*reading.missing, *(fqn for fqn in unfound if fqn not in reading.missing)),
        search_failures=reading.search_failures,
        numbers=numbers,
    )


def verdict_json(verdict: Mapping[str, Any], item: KnowledgeReviewItem) -> str:
    """One accepted verdict as it is stored on its request — the reviewer's own words, as JSON, with
    the task it answers: its form, its entry and the other entry of a pair. A stored verdict is read
    by itself (`marks_of`, the applier), so it names what it is about."""
    stored = {
        **dict(verdict),
        "form": item.task,
        "entry_fqn": item.entry_fqn,
        "other_entry_fqn": item.other_entry_fqn if item.task == KNOWLEDGE_REVIEW_TASK_PAIR else "",
    }
    return json.dumps(stored, ensure_ascii=False, sort_keys=True)


def _knowledge_address(fqn: str) -> str:
    """``<project>::knowledge/<type>/<id>`` and ``knowledge/<type>/<id>`` name one entry."""
    return fqn.strip().split("::", 1)[-1]


#: The marks a verdict sets (R-KR-48). A code task: the entry is outdated — a description — or the
#: code diverges from it — a decision. A pair task: one entry supersedes the other, or they dispute.
MARK_OUTDATED: Final = "outdated"
MARK_CODE_DIVERGES: Final = "code_diverges"
MARK_SUPERSEDES: Final = "supersedes"
MARK_SUPERSEDED_BY: Final = "superseded_by"
MARK_DISPUTES: Final = "disputes"
_PAIR_MARKS: Final[Mapping[str, str]] = {
    REPLACES: MARK_SUPERSEDES, REPLACED_BY: MARK_SUPERSEDED_BY, DISPUTES: MARK_DISPUTES,
}


def stored_verdict(answer_json: str) -> Mapping[str, Any]:
    """A stored verdict as an object — empty when it is not one."""
    try:
        verdict = json.loads(answer_json) if answer_json else {}
    except ValueError:
        return {}
    return verdict if isinstance(verdict, Mapping) else {}


def is_task_verdict(verdict: Mapping[str, Any]) -> bool:
    """A verdict of a task (KC-2.19) — not one of the withdrawn open review, which stated a position."""
    return verdict.get("form") in (KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR)


def marks_of(answer_json: str) -> frozenset[str]:
    """The marks a stored verdict sets on its entries (R-KR-48), each naming what it is.

    Two verdicts agree when these sets are equal — a mark names its kind and, for a pair, the other
    entry, so "replaces A" and "replaces B" are a disagreement. A measurement is never marked by
    code (R-KR-15), and an entry that holds, or one code cannot judge, carries no mark.
    """
    verdict = stored_verdict(answer_json)
    if verdict.get("outcome") != REVIEWED or not is_task_verdict(verdict):
        return frozenset()
    if verdict["form"] == KNOWLEDGE_REVIEW_TASK_PAIR:
        mark = _PAIR_MARKS.get(str(verdict.get("relation") or ""))
        other = _knowledge_address(str(verdict.get("other_entry_fqn") or ""))
        return frozenset({f"{mark} {other}"}) if mark and other else frozenset()
    if verdict.get("still_holds") != OUTDATED:
        return frozenset()
    kind = verdict.get("kind")
    if kind == "decision":
        return frozenset({MARK_CODE_DIVERGES})
    if kind == "code_description":
        return frozenset({MARK_OUTDATED})
    return frozenset()


#: The relations that say one entry REPLACES another — what the known-answer set measures (R-KR-20).
REPLACEMENT_MARKS: Final = (MARK_SUPERSEDES, MARK_SUPERSEDED_BY)


def replacement_action(relation: str, target_fqn: str) -> str:
    """The mark `marks_of` names for ``relation`` to ``target_fqn`` — an expected answer's spelling."""
    return f"{relation} {_knowledge_address(target_fqn)}"


def replacement_actions(answer_json: str) -> frozenset[str]:
    """What a verdict says is replaced, as `marks_of` names it (R-KR-20)."""
    return frozenset(
        mark for mark in marks_of(answer_json) if mark.split(" ", 1)[0] in REPLACEMENT_MARKS
    )


# --- dates: which code can show a claim false ------------------------------------------------------


def _moment(value: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value.strip()) if value and value.strip() else None
    except ValueError:
        return None
    if moment is not None and moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment


def code_predates_claim(committed_at: str, written_at: str) -> bool | None:
    """Whether code committed at ``committed_at`` is OLDER than a claim written at ``written_at`` —
    None when either time is missing or unreadable, so "unknown" is never read as an order.

    The reader's label (ADR-195 §6) needs all three: older code cannot show the claim false, newer
    code can, and an unknown order is said to be unknown.
    """
    committed, written = _moment(committed_at), _moment(written_at)
    if committed is None or written is None:
        return None
    return committed < written


# --- the second opinion (KC-2.6, KC-2.18, R-KR-51) -------------------------------------------------

#: Where a person names the model of the second opinion — a project setting since KC-2.18
#: (R-KR-51), off until chosen; the sentence a refusal ends with points here.
SECOND_OPINION_SETTING: Final = "Settings > Knowledge review > Second opinion"
def _model_words(model: str) -> set[str]:
    return set(re.split(r"[-_.:/\s]+", model.strip().lower())) - {""}


def reviewer_model(models: Iterable[str]) -> str:
    """The model that answered a pass, as the API named it — a dated id, not a family — or "" when
    nothing says who answered (R-KR-20).

    The model itself, not its family: a measurement of Opus 5 says nothing about Opus 5.5, and the
    precision a project chooses its reviewer by is per model (R-KR-39). A pass answered by several
    models (a fallback inside the CLI) names each once, in order, joined by "+": a measurement made
    with one is not a measurement of the other.
    """
    named: list[str] = []
    for model in models:
        name = model.strip()
        if name and name not in named:
            named.append(name)
    return "+".join(named)


def prompt_identity_of(prompt: str, tools: str, schema: Mapping[str, Any]) -> str:
    """A short fingerprint of a reviewer's prompt, its allowed tools and its answer's schema."""
    text = "\n\0\n".join((prompt, tools, json.dumps(schema, sort_keys=True, ensure_ascii=False)))
    return "kr-" + hashlib.sha256(text.encode()).hexdigest()[:16]


@functools.cache
def knowledge_review_prompt_identity() -> str:
    """The fingerprint of what this code tells the knowledge reviewer, besides the tasks (R-KR-20).

    WHAT IT DOES NOT SEE: the model's own behaviour, the MCP tools' descriptions on the server, the
    code and entries under review — a change there changes the reviewer and leaves this the same.

    A review is TWO calls (KR-8), and one fingerprint covers both: the short call's prompt, its (empty)
    tool surface and its schema, then the agent's prompt, its allowlist and its schema — six summands,
    and a change to any one of them moves the fingerprint. Each prompt is rendered with the probe tasks
    the route sends its tier (`tier_of`, KR-65), so the route is part of what is fingerprinted: a task
    answered by another tier is answered by another reviewer. One fingerprint rather than two because
    the reviewer a measurement describes is the whole of what answers a project's tasks. A measurement
    counts only for the fingerprint it was made with, and the host worker reports the one its own code
    computes — a worker older than the stack is named as what it is.
    """
    job, material = _identity_probe()
    # The first four summands ride in the `prompt` argument, the last two in their own: the helper
    # joins its three arguments with one separator, so this is the concatenation of all six.
    short = "\n\0\n".join((
        knowledge_review_short_prompt(job, _routed(job, material, TIER_SHORT)),
        SHORT_CALL_TOOLS,
        json.dumps(knowledge_review_output_schema(TIER_SHORT), sort_keys=True, ensure_ascii=False),
    ))
    return prompt_identity_of(
        f"{short}\n\0\n{knowledge_review_prompt(job, _routed(job, material, TIER_AGENT))}",
        KNOWLEDGE_REVIEW_ALLOWED_TOOLS,
        knowledge_review_output_schema(TIER_AGENT),
    )


def _routed(
    job: KnowledgeReviewInput, material: Mapping[str, TaskMaterial], tier: str,
) -> dict[str, TaskMaterial]:
    """The material of the tasks of ``job`` the route sends ``tier`` (`tier_of`) — what that tier's
    prompt is rendered with: a prompt asks exactly the tasks it has material for."""
    return {
        item.request_fqn: material[item.request_fqn] for item in job.items
        if item.request_fqn in material and tier_of(item.task) == tier
    }


def knowledge_review_prompt_parts() -> dict[str, str]:
    """The fingerprint of each part of what the reviewer is told (KR-18), by part name.

    The common `knowledge_review_prompt_identity` remains the identity a measurement is signed with;
    these are finer, and they exist for exactly one decision: a new set under a changed prompt carries
    the answers of the probes whose parts did not move (`claim_review_calibration`) instead of asking
    every probe again. One part per task kind, rendered as the route asks it (KR-65): the short call's
    prompt with the pair probe alone, the agent's with the code probe alone — so a change to what a
    pair is told does not move the part a code probe was answered by, nor the other way round.
    """
    job, material = _identity_probe()
    code, pair = job.items
    return {
        PROMPT_PART_SHORT_PAIR: prompt_identity_of(
            knowledge_review_short_prompt(replace(job, items=[pair]), {pair.request_fqn: material[pair.request_fqn]}),
            SHORT_CALL_TOOLS,
            knowledge_review_output_schema(TIER_SHORT),
        ),
        PROMPT_PART_AGENT: prompt_identity_of(
            knowledge_review_prompt(replace(job, items=[code]), {code.request_fqn: material[code.request_fqn]}),
            KNOWLEDGE_REVIEW_ALLOWED_TOOLS,
            knowledge_review_output_schema(TIER_AGENT),
        ),
    }


def _identity_probe() -> tuple[KnowledgeReviewInput, dict[str, TaskMaterial]]:
    """The one code task and one pair task `knowledge_review_prompt_identity` renders the prompts
    with — fixed, so the fingerprint moves only with what this code tells the reviewer."""
    code = KnowledgeReviewItem(
        request_fqn="identity::claim-review-request/0", task=KNOWLEDGE_REVIEW_TASK_CODE,
        entry_fqn="identity::knowledge/note/0", entry_title="an entry", entry_type="note",
        reasons=["code_changed"], from_commit="1" * 40,
        symbols=[KnowledgeReviewSymbol(
            identity="f", name="f", kind="Function", file_path="m.py", start_line=1, end_line=2,
            fingerprint_now="b", fingerprint_checked="a",
        )],
        symbols_total=1,
    )
    pair = KnowledgeReviewItem(
        request_fqn="identity::claim-review-request/1", task=KNOWLEDGE_REVIEW_TASK_PAIR,
        entry_fqn="identity::knowledge/note/1", entry_title="a newer entry", entry_type="note",
        reasons=["similar_entry"], other_entry_fqn="identity::knowledge/note/0",
        other_entry_title="an entry", other_entry_type="note",
    )
    job = KnowledgeReviewInput(branch="main", commit="0" * 40, items=[code, pair])
    material = {
        code.request_fqn: TaskMaterial(body="the body", diff="-a\n+b"),
        pair.request_fqn: TaskMaterial(body="the newer body", other_body="the body"),
    }
    return job, material


def confirmation_models(preference: Sequence[str], answered_by: Iterable[str]) -> list[str]:
    """The models, in the order preferred, that may give another opinion after ``answered_by``.

    A preferred name is left out when it IS a model that answered, or names its family — "sonnet"
    is the family of every ``claude-sonnet-<version>``. Which model an alias resolves to is known only after it
    answers, so `settle` checks that again on the models that actually did.

    A trailing CONTEXT-WINDOW qualifier is not a second model: ``deepseek-flash[1m]`` and
    ``deepseek-flash`` are one model, and a second opinion by one about the other would be
    the same model asking itself (``ai_council_shared.model_ids``).
    """
    used = [
        model_without_context_qualifier(model).strip().lower()
        for model in answered_by if model.strip()
    ]
    words = set().union(*(_model_words(model) for model in used)) if used else set()
    return [
        name for name in preference
        if name.strip()
        and model_without_context_qualifier(name).strip().lower() not in used
        and name.strip().lower() not in words
    ]


@dataclass(frozen=True)
class PassReading:
    """One pass's word on one task."""

    #: The model the pass asked for; "" — the host worker's default.
    model: str = ""
    #: The models that actually answered, as the worker reported them.
    answered_by: tuple[str, ...] = ()
    #: The accepted verdict, as stored; "" — this pass gave no answer for the task.
    answer_json: str = ""
    #: Why there is no answer — refused, could not review, failed, not returned.
    problem: str = ""
    #: The marks the verdict sets (`marks_of`).
    marks: frozenset[str] = frozenset()
    #: Which tier of the run answered it — `TIER_SHORT` or `TIER_AGENT` (KR-8); "" from a worker
    #: older than the field. It is a property of the ANSWER, not of the pass: a second opinion's
    #: run has its own two tiers, and a verdict that stands names the tier that produced IT.
    tier: str = ""


@dataclass(frozen=True)
class Settlement:
    """What stands after the passes over one task."""

    #: The pass whose verdict stands; None — none does.
    stands: int | None = None
    #: The models whose pass confirmed the marks of the verdict that stands.
    confirmed_by: tuple[str, ...] = ()
    #: Why nothing stands — the sentence the request carries until it is asked again.
    cause: str = ""
    #: The first verdict marks and no second opinion confirmed it: none has been asked yet, or the
    #: one asked named other marks — then it stands held for a person (`unconfirmed_hold`).
    needs_another: bool = False
    #: Whether an independent second pass named the same marks as the first; None when no second
    #: pass could be compared (none ran, it gave no answer, or it was not another model).
    agreed: bool | None = None


def _who(reading: PassReading) -> str:
    return ", ".join(reading.answered_by) or reading.model or "the worker's default model"


def _said(reading: PassReading) -> str:
    return ", ".join(sorted(reading.marks)) or "nothing"


def _not_another_model(reading: PassReading, earlier: Sequence[PassReading]) -> str:
    if not reading.answered_by:
        return (
            f"the pass asked of {reading.model or 'the default model'} did not say which model "
            f"answered, so it cannot count as another model's opinion"
        )
    if any(not e.answered_by for e in earlier):
        return (
            "an earlier pass did not say which model answered, so no later pass can be shown to be "
            "another model's opinion"
        )
    shared = sorted({m for e in earlier for m in e.answered_by} & set(reading.answered_by))
    if shared:
        return (
            f"a confirming pass ran the same model as an earlier one ({', '.join(shared)}), so its "
            f"word proves nothing. Next step: choose a second opinion of another family in "
            f"{SECOND_OPINION_SETTING}"
        )
    return ""


def settle(passes: Sequence[PassReading]) -> Settlement:
    """What stands after the first pass over one task and, where one was asked, the second opinion.

    The first pass is an accepted verdict. When it sets no mark it stands alone. When it marks, it
    stands confirmed when another model's pass, blind to it, names the same marks; a second opinion
    naming other ones calls no third (KC-2.18) — the result still ``needs_another``, and the first
    verdict stands held for a person (`unconfirmed_hold`). A pass without an answer, or by a model
    that already answered, confirms nothing.

    What it does not do: make the passes independent. They are models of one vendor (owner's
    decision Q-KR-04) and err together more often than models of two would.
    """
    first = passes[0]
    if not first.marks:
        return Settlement(stands=0)
    if len(passes) == 1:
        return Settlement(needs_another=True)
    second = passes[1]
    if second.problem:
        return Settlement(cause=(
            f"the verdict would mark the entry ({_said(first)}), and the second opinion asked for "
            f"it did not come: the second pass ({_who(second)}) {second.problem}. Nothing was "
            f"applied; the queue asks again"
        ))
    refusal = _not_another_model(second, passes[:1])
    if refusal:
        return Settlement(cause=refusal)
    if second.marks == first.marks:
        return Settlement(stands=0, confirmed_by=second.answered_by, agreed=True)
    return Settlement(needs_another=True, agreed=False)


def unconfirmed_hold(passes: Sequence[PassReading], *, second_opinion: str) -> str:
    """Why a verdict that stands is held for a person rather than applied on its own — "" when it
    is not held (KC-2.18, KC-2.19).

    A verdict that sets no mark is never held. One that marks is held only where the project names
    a second opinion (R-KR-51) and that opinion did not confirm it: it disagreed, or it could not be
    asked because the model named is of the family that answered first. With no second opinion
    named, a mark applies on its own — the project chose to trust the one model.
    """
    first = passes[0]
    if not first.marks or not second_opinion:
        return ""
    if len(passes) < 2:  # noqa: PLR2004 — the second pass, the only one asked
        return (
            f"the project's second opinion ({second_opinion}) could not be asked: it is of the "
            f"family that answered first ({_who(first)}). A person applies it or not. Next step: "
            f"choose a second opinion of another family in {SECOND_OPINION_SETTING}"
        )
    second = passes[1]
    if second.marks == first.marks:
        return ""
    return (
        f"the second opinion disagreed — {_who(first)}: {_said(first)}; {_who(second)}: "
        f"{_said(second)}. A person applies it or not"
    )
