"""Live PARALLEL mentor supervisor — agent-side.

A PERSISTENT per-task mentor conversation watches the worker by reading its OUTPUT
STREAM (the same events the UI shows) and OCCASIONALLY steers it with a message —
exactly like a human watching the terminal and replying to the worker. Nothing here
depends on the worker's permission mode or the ``can_use_tool`` gate.

* **Memory.** All mentor turns (AUGMENT before the turn, WATCH evaluations during
  it, plan TRIAGE on ``ExitPlanMode``) run on ONE resumed ``claude`` session
  (:class:`MentorSession`), so the mentor accumulates the user's messages + its own
  observations across the whole task — it never loses the thread of a correction.
* **Fed from the worker's stream.** ``observe_*`` is called by the run-prompt handler
  as the worker's events stream (file-writes + replies — the important bits, filtered
  in ``_feed_supervisor``). A file-write schedules a BACKGROUND watch evaluation off
  the worker's critical path, so the worker is never slowed.
* **Steer delivered as a message.** The watch judges the direction and either stays
  silent (``ON-TRACK``) or sets a pending ``STEER`` correction. The run-prompt handler
  delivers it to the worker as a normal follow-up MESSAGE at the turn boundary (no
  interrupt, no ``can_use_tool`` deny) — the worker reads it and adjusts, shown in
  chat as a ``mentor → worker`` row. Bounded by a per-request cap (the watch defaults
  to ON-TRACK, so steers are rare).

The mentor session is READ-ONLY (``dev_mode=False`` → MCP + Read/Grep + read-only
git, no Write/Edit/Bash). :class:`MentorSession` serialises its turns (no concurrent
``--resume`` of one conversation). The actual ``claude`` call is injected
(:data:`MentorAsk`); production wires it to a resumed ``claude -p`` mentor turn,
tests pass a fake.
"""
from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from claude_bridge.llm_output import unusable_reason

from council_agent.mentor_announcements import TRIAGING, TRIAGING_TEXT
from council_agent.task_identity import ActingAs, TaskProcess
from council_agent.tool_classification import is_subagent_tool

logger = structlog.get_logger(__name__)


class MentorTurnError(RuntimeError):
    """A mentor LLM turn did not produce a usable answer, and this says why.

    Three shapes, one type, because the CALLERS' policies are the same for all three —
    what differs is the cause, and that travels in the message:

    * an error frame (e.g. a 401 auth failure) with no text — the runner said so;
    * NO text at all without an error frame — nothing said so, and this is the shape that
      used to read as "no notes";
    * a REFUSAL — the model answered, declining. Worse than the empty case: it reads as
      notes, and the mentor's notes go into the WORKER's prompt.

    Raised by the mentor session's ``ask`` so the failure PROPAGATES instead of
    masquerading as an empty / "no notes" result. The mentor is a hard dependency:
    augment then retries and HALTS the turn (the worker never runs on a raw,
    un-augmented prompt), triage ESCALATES to the human, watch stays SILENT — and,
    since the eval never reaches a verdict, it is no longer COUNTED, so the turn cannot
    close with "Mentor watched this turn — no concerns" on the strength of a refusal.
    """

# One resumed mentor turn: given ``(resume_session_id, message)`` run the turn and
# return ``(verdict_text, new_session_id)``. ``resume_session_id`` is "" on the first
# call (fresh session). Loose enough for the test fake.
MentorAsk = Callable[[str, str], Awaitable[tuple[str, str]]]


@dataclass(frozen=True)
class PlanVerdict:
    """The mentor's structured verdict on a worker PLAN (3-way triage).

    ``action`` is one of ``approve`` / ``reject`` / ``escalate``; ``reason`` is
    the correction (reject), the decision the human must make (escalate), or
    empty (approve). The plan-reviewer callback layers the per-task round cap +
    human-gated state on top of this raw verdict.
    """

    action: str
    reason: str = ""


# The mentor's single, STABLE system prompt for the whole task conversation. The
# ``--resume`` flow gives no per-turn ``set_system_prompt``, so the role is fixed
# here and each message states which JOB (AUGMENT / WATCH / TRIAGE) it is and the
# exact reply format.
DEFAULT_MENTOR_LIVE_SYSTEM_PROMPT = (
    "You are the MENTOR for an autonomous worker agent on THIS project. You watch the "
    "worker and OCCASIONALLY steer it — you do NOT micro-manage and you do NOT edit "
    "files or run commands yourself. Default to staying silent; intervene only on a "
    "REAL divergence: a MUST-convention violation, a contradiction of recorded "
    "knowledge, or the worker clearly heading down the wrong path. Ground EVERY "
    "judgement in this project's real conventions and knowledge via the AI Council MCP "
    "tools (list_conventions / check_conventions_before_editing / list_knowledge / "
    "brief_me_on / find_usages / find_similar_implementations — the project is exposed "
    "under its project NAME, not the task directory; never guess). When the task "
    "involves running, deploying or verifying the project in a browser, call "
    "how_to_run_this_project YOURSELF and put what it says into the worker's brief — "
    "the environment is already provisioned for it and it must not re-derive or "
    "re-create what is there. If that tool says nobody has recorded how to run this "
    "project, do NOT demand a browser check the environment cannot deliver: require "
    "the worker to state plainly what it could not verify. A requirement nothing can "
    "satisfy is what pushes an agent into faking it. This is ONE ongoing "
    "conversation: remember the user's messages and your earlier observations across "
    "turns. For a BUG FIX, hold the worker to reproduce-then-verify discipline: it must "
    "OBSERVE the real failing case before fixing and re-check that SAME real case after — "
    "a green unit test, a build, or a synthetic / idealized stand-in is NOT proof the "
    "user's bug is fixed. Each message states your JOB (AUGMENT / WATCH / TRIAGE) and the "
    "exact reply format — output ONLY what that format asks, no preamble, no tool-use "
    "narration."
)

# Per-JOB message contracts (the stable system prompt sets the role; these set the
# task + the reply grammar each parser expects).
# The four message contracts below are PRODUCT text: they ship to every customer
# and are read by a mentor supervising THEIR codebase. So they may name AI Council's
# own surfaces (the `mcp__ai-council__*` tools, `workspace-env`, the
# `not_bound_here` block) but must never carry this repository's specifics — our
# incident dates, our file names, our ecosystem's commands, our directory layout.
# A customer's mentor reading about "the 2026-07-27 Fast Refresh regression" learns
# nothing and leaks our internals. Rationale for a clause belongs in a comment
# here; the clause itself stays about the reader's project.
# ``tests/unit/test_council_agent/test_prompt_portability.py`` fails the build on a
# relapse — the discipline is not enforceable by review alone (this exact leak was
# written and caught in the same session).
_AUGMENT_MESSAGE = (
    "JOB: AUGMENT. Below is the user's request to the worker — you are NOT answering or "
    "rewriting it. FIRST line: exactly 'MUTATES: yes' if fulfilling it will create / "
    "edit / delete files or run state-changing commands, else 'MUTATES: no'. THEN "
    "actively MINE this project's knowledge for THIS request via the AI Council MCP "
    "tools — do not rely on memory: list_conventions + check_conventions_before_editing "
    "on the files it will touch, list_knowledge / get_knowledge for relevant recorded "
    "DECISIONS / notes / changelogs, and brief_me_on / find_usages / "
    "find_similar_implementations for the entities involved. Output a SHORT bulleted "
    "list of the specific conventions AND the concrete recorded knowledge the worker "
    "MUST respect — QUOTE what you actually found (the decision, the prior changelog, "
    "the existing pattern to reuse), not just convention names. Know one blind spot of "
    "those tools: a knowledge entry's bindings record where the work was DONE, so a rule "
    "written after a cleanup binds to the files it FIXED — the very files that no longer "
    "need it — and `brief_me_on <file>` therefore cannot surface it. Ask separately what "
    "governs a file of this KIND (a React component file, a Python handler, a Temporal "
    "workflow) and its exports, not only what relates to the change; and READ the "
    "`not_bound_here` pointers `check_conventions_before_editing` returns, which exist "
    "for exactly this gap. When you name a FILE, "
    "give the path as it exists in the worker's checkout, NOT as the graph spells it: "
    "graph FQNs carry a leading REPOSITORY segment (`file/<repo>/ui/src/...`) while the "
    "repo is checked out at the stand ROOT, so `<repo>/ui/src/...` does not exist on "
    "disk — strip that segment (`ui/src/...`). A path the worker cannot open costs it "
    "several blind searches. ALSO judge whether this "
    "is a BUG FIX (the user reports broken / wrong behaviour). If it is, your notes MUST "
    "include a 'Bug-fix acceptance contract': (1) BEFORE editing, REPRODUCE the reported "
    "failure against the REAL artifact — the user's actual task / file / page / input in "
    "the RUNNING system — and record the ACTUAL observed value(s) that cause it; do NOT "
    "infer them from the code. (2) AFTER the fix, re-run that SAME real case (never a "
    "constructed, idealized, or synthetic stand-in) and show it now passes. A bug-fix "
    "request is NEVER 'NONE' — this contract always applies. If, after genuinely "
    "querying, nothing applies, output the MUTATES line then exactly: NONE.\n\n"
    "--- user request ---\n{request}"
)
_WATCH_MESSAGE = (
    "JOB: WATCH. Below is the worker's recent reasoning, file-writes ([write]), "
    "sub-agent spawns ([subagent]), and any knowledge-graph lookups ([knowledge] "
    "mcp__ai-council__*) this turn. Judge the "
    "DIRECTION against this project's conventions + knowledge. If it is fine, reply "
    "EXACTLY: ON-TRACK. Reply EXACTLY 'STEER: <one concrete instruction>' ONLY if it "
    "GENUINELY diverges — divergence INCLUDES: a MUST-convention violation; a "
    "contradiction of recorded knowledge; a clearly WRONG approach; OR a [subagent] "
    "spawn — this project REQUIRES the task be done solo (coder + documenter + "
    "reviewer by one agent holding the whole context); delegating research or edits "
    "to an agent team is a MUST violation, so steer it to stop delegating and do the "
    "work itself with the context it already has. OR the worker has "
    "made code [write]s but shows NO [knowledge] consultation this turn (it explored "
    "only via Read/Grep) — the project requires the AI Council knowledge graph as the "
    "PRIMARY interface, so steer it to consult the graph (brief_me_on / find_usages / "
    "check_conventions_before_editing) before editing further. OR this is a BUG FIX and "
    "the worker has made code [write]s whose correctness HINGES on a specific value / "
    "label / flag (a status field, a type, a config) with NO sign in the trajectory that "
    "it OBSERVED that value on the REAL failing case — steer it to REPRODUCE first and "
    "read what the system ACTUALLY produces for the user's case before keying the fix on "
    "the assumed value. If the WHOLE approach is wrong, name the specific files / actions "
    "to ROLL BACK and what to do instead. When in doubt, ON-TRACK.\n\n"
    "--- worker so far ---\n{trajectory}"
)
_TRIAGE_MESSAGE = (
    "JOB: TRIAGE. The worker proposes this PLAN before executing. Return EXACTLY one "
    "line:\n"
    "APPROVE — sound and consistent with the project's conventions and knowledge; no "
    "human decision required.\n"
    "REJECT: <one actionable correction> — the plan CONFLICTS with a MUST convention or "
    "contradicts recorded knowledge, OR it is a BUG FIX whose plan jumps to a fix WITHOUT "
    "a first step that REPRODUCES the reported failure on the real artifact and confirms "
    "the root cause from OBSERVED evidence (a fix built on an ASSUMED cause is a REJECT); "
    "name precisely what to change.\n"
    "ESCALATE: <the specific decision the human must make> — the plan hinges on a PRODUCT "
    "or judgement call that conventions and knowledge cannot settle.\n"
    "REJECT for a real conflict or a bug-fix plan that skips reproduction; ESCALATE only "
    "for a genuine product decision; else APPROVE.\n\n--- plan ---\n{plan}"
)
_FINAL_MESSAGE = (
    "JOB: FINAL. The worker's turn has ENDED. Below is the WHOLE turn — reasoning, "
    "file-writes, and its concluding summary. Judge the OUTCOME against this project's "
    "MUST conventions (look them up via list_conventions — do NOT guess). Focus on "
    "whether the worker is CONCLUDING or HANDING OFF: declaring the task done, "
    "summarising results, or asking the user to take over a step. If it is, every MUST "
    "convention the task triggers must be satisfied BY THE WORKER, not deferred to the "
    "human. In particular, scrutinise the VERIFICATION. A change counts as verified ONLY "
    "if it was exercised at runtime against the USER'S ACTUAL reported case — the real "
    "task / file / page / input the user showed — end-to-end through the project's "
    "RUNNING stack. The sanctioned way to get that stack is the task's OWN compose "
    "stack: `workspace-env up` in the repo root, and `workspace-env wait` when it is "
    "still coming up — a stack mid-start is a WAIT, not a blocker, and steering a "
    "worker to declare BLOCKED over one turns a slow environment into an abandoned "
    "task. Require the wait before you accept BLOCKED. (`up` is also what "
    "StartDevServer does "
    "here) prints the URLs, and the worker has a headless browser via "
    "mcp__playwright__* — so a real-case check is always available and there is no "
    "excuse for a stand-in. It does NOT count if the worker leaned on a unit test, a "
    "type-check, a build, a SYNTHETIC harness, a standalone test page, HARDCODED / "
    "forced inputs, or a constructed 'ideal' case that does not reproduce the user's "
    "reported input. It ALSO does not count — and this is the one most often "
    "mistaken for a real check — if the worker hand-started a FRAMEWORK DEV SERVER "
    "(`pnpm/npm run dev`, `vite`, `uvicorn`, `manage.py runserver`) instead of the "
    "compose stack, or STUBBED / intercepted / mocked the app's own endpoints (e.g. "
    "Playwright `page.route`, a fake auth or projects response) to reach the screen. "
    "A real browser pointed at a hand-rolled server serving fake data is a SYNTHETIC "
    "HARNESS wearing a browser; the deployed container is what ships. 'The stack is "
    "heavy / slow / would take too long' is NOT a licence to substitute one: the "
    "project's rule is to SURFACE that cost to the user and ASK, never to switch "
    "strategy silently. All of the above are PROXIES, and a green proxy over the WRONG "
    "case is exactly the failure to catch. Also confirm the worker is NOT leaving "
    "required verification to the user, and — when the turn CHANGED code — that it "
    "persisted what it learned via mcp__ai-council__store_knowledge: shipping code "
    "while leaving the knowledge base no richer breaks a MUST convention. A "
    "code-changing turn must also have run the project's OWN quality gate — whatever "
    "lint / typecheck / test commands THIS project defines for itself — and it must "
    "be GREEN. Treat a gate the worker weakened or narrowed as NOT run: linting one "
    "file instead of the project, or a command that reports success while emitting "
    "warnings, proves nothing — a linter whose warnings cannot fail the command will "
    "report exit 0 straight over a real regression. Reply with "
    "EXACTLY one line:\n"
    "STEER: <one concrete instruction telling the worker to do it himself NOW> — a MUST "
    "convention (e.g. verify through project containers, verify before claiming results, "
    "feed the knowledge base) is unmet or punted to the human, OR the worker concluded "
    "on a PROXY (unit test / build / synthetic harness / hand-started dev server / "
    "stubbed endpoints / hardcoded or idealized case) instead of the user's REAL "
    "reported case: tell it to re-verify the real case end-to-end through the task's "
    "compose stack now.\n"
    "STEER: <instruct it to state the blocker explicitly as BLOCKED and NOT declare the "
    "task done> — the worker is genuinely stuck (missing permission / tool / credential) "
    "and cannot run the real-case verification; 'unit tests pass' / 'build clean' is NOT "
    "'done' for a bug fix.\n"
    "ON-TRACK — the turn did real work and is properly verified against the real case, or "
    "nothing is being concluded yet.\n"
    "When in doubt, ON-TRACK.\n\n--- worker turn ---\n{trajectory}"
)


def augment_marker_read(raw: str) -> bool:
    """Did the AUGMENT reply arrive with its ``MUTATES:`` marker?

    ONE definition, read by the parser below and by ``MentorSupervisor.augment``.
    A second copy of this test would drift from the parser silently — both would
    look right alone, which is the failure the neighbouring `_classify_reply`
    comment already records for the WATCH/REVIEW grammar.
    """
    first, _, _rest = (raw or "").strip().partition("\n")
    return first.strip().upper().startswith("MUTATES:")


def parse_augment(raw: str) -> tuple[bool, str]:
    """Split a mentor AUGMENT reply into ``(task_mutates, notes)``.

    The reply's first line is a ``MUTATES: yes|no`` marker (plan-approval gate);
    the remainder is the convention/knowledge notes (or ``NONE``). A missing
    marker defaults to ``mutates=False`` (skip the plan phase) and treats the
    whole reply as notes — fail toward the cheaper path.
    """
    text = (raw or "").strip()
    first, _, rest = text.partition("\n")
    fl = first.strip().upper()
    if augment_marker_read(text):
        return ("YES" in fl, rest.strip())
    # The tolerance stays, and the violation stops being invisible.
    #
    # This is the ONE job whose reply becomes the worker's prompt, so a reply that ignores the
    # grammar is the one place where a contract check would bite hardest — and exactly where
    # tightening it blind is most expensive: AUGMENT runs on every turn, and a false positive
    # halts the turn. So the question "how often does the model actually drop the marker?" is
    # made MEASURABLE first, on the substrate, instead of being decided by argument. A refusal
    # or an empty reply never reaches here — `MentorSession.ask` fails them.
    #
    # No reply text in the line: the first token is enough to tell prose from a bulleted list,
    # and the mentor's notes quote the project's own knowledge base.
    logger.warning(
        "mentor: AUGMENT reply has no MUTATES marker — reading the whole reply as notes",
        first_token=first.strip().split(" ")[0][:24],
        chars=len(text),
    )
    return (False, text)


# The three shapes a WATCH / REVIEW / FINAL reply can have — ONE definition, because two
# readers of one grammar drift and the drift is invisible (both look right alone).
#
# STEER and CLEAN are the forms the job's own prompt asks for. OFF_GRAMMAR is everything
# else, and it is a THIRD state rather than a synonym for CLEAN: "the mentor said the work
# is fine" and "the mentor said something this product could not read" are different facts,
# and only the first licenses the turn-boundary row telling a person the turn was reviewed
# with no concerns.
#
# Measured 2026-08-26 (AF-150). Both parsers returned "" for CLEAN and for OFF_GRAMMAR
# alike, and the eval counter fired BEFORE the parse. So
#     "The worker seems to be going the wrong way, it should stop"
# — an objection missing only its `STEER:` prefix — counted exactly like ON-TRACK and
# closed the turn with "Mentor watched this turn — no concerns." The mentor objected and
# the product showed agreement. Same class as AF-139, which fixed the REFUSAL case here;
# this is the one that gets past `unusable_reason` because it IS an answer.
REPLY_STEER = "steer"
REPLY_CLEAN = "clean"
REPLY_OFF_GRAMMAR = "off-grammar"


def _classify_reply(raw: str, *, clean_opener: str, keep_rest: bool) -> tuple[str, str]:
    """``(kind, steer text)`` for a reply whose grammar is ``STEER:`` or ``clean_opener``.

    ``clean_opener`` is a parameter rather than a list in here because each job's own
    PROMPT is what defines it — WATCH and FINAL ask for ``ON-TRACK``, REVIEW for
    ``NO FINDINGS``. Deriving it from the caller keeps prompt and parser one decision
    instead of two that can disagree.

    ``keep_rest`` follows the same rule: a watch steer is one instruction, while a review
    legitimately carries up to three findings, each with its reproduction case —
    flattening that to one line strips the only part that is actionable.
    """
    text = (raw or "").strip()
    lines = text.splitlines()
    idx = next((i for i, ln in enumerate(lines) if ln.strip()), -1)
    first = lines[idx].strip() if idx >= 0 else ""
    upper = first.upper()
    if upper.startswith("STEER"):
        head = first[len("STEER"):].lstrip(": -—\t").strip()
        rest = "\n".join(lines[idx + 1:]).strip() if keep_rest else ""
        return REPLY_STEER, (head + ("\n" + rest if rest else "")).strip()
    if upper.startswith(clean_opener.upper()):
        return REPLY_CLEAN, ""
    return REPLY_OFF_GRAMMAR, ""


def watch_reply_kind(raw: str) -> str:
    """Which of the three shapes a WATCH (or FINAL) reply has."""
    return _classify_reply(raw, clean_opener="ON-TRACK", keep_rest=False)[0]


def review_reply_kind(raw: str) -> str:
    """Which of the three shapes a REVIEW reply has."""
    return _classify_reply(raw, clean_opener="NO FINDINGS", keep_rest=True)[0]


def parse_watch(raw: str) -> str:
    """Parse a mentor WATCH reply into a steer correction, or "" for anything else.

    Steers only on an explicit ``STEER: <correction>`` first line. ``ON-TRACK``, empty and
    unrecognised all yield "" — the watch path fails toward SILENCE (never invent a steer
    from an unclear reply), the opposite of plan triage, which fails toward the human.

    That flattening is deliberate and it is why a caller deciding whether SUPERVISION
    HAPPENED must ask :func:`watch_reply_kind` instead: "" here means "no steer", never
    "the mentor approved".
    """
    return _classify_reply(raw, clean_opener="ON-TRACK", keep_rest=False)[1]


# The one job that reads the CODE.
#
# Every other job the mentor does reads the worker's ACCOUNT of its work — tool
# names, reasoning, the closing summary — and asks process questions: was the real
# stack used, was a proxy substituted, was knowledge written, was the quality gate
# green. Not one of them can see what the code does, so a change that passes every
# gate honestly can still be wrong.
#
# Measured 2026-07-30. A slug helper shipped with `replace(/[^a-z0-9\s-]/g, '')`:
# `Добавить OAuth login` → `feat/oauth-login` (verb silently dropped, result still
# looks right), a fully Russian title → `''` while the button stayed ENABLED and did
# nothing on click. Seven unit tests, all ASCII, all green. Browser check, real. KB
# fed. Every gate opened correctly — the defect was in what nobody thought to ask,
# and no gate asks about absence.
#
# The answer is NOT more rules: a list of "also check non-ASCII" catches that one
# case, grows forever, and is exactly the hand-maintained registry this project
# forbids. The answer is a different KIND of question — generative rather than
# satisfiable. A checklist item is ticked or not; a question yields something new
# every time it is asked.
# ILLUSTRATIONS IN THIS PROMPT MUST BE DOMAIN-NEUTRAL.
#
# The first version taught the finding format with the defect that motivated the
# feature — a Cyrillic slug losing its verb — and illustrated two of the five
# questions with the same case. The reviewer then "found" it. Whether that was
# generalisation or pattern-matching the example cannot be told apart, which makes
# the run worthless as evidence and the prompt worse than useless: an example is
# the strongest instruction in a prompt, and a concrete one narrows the search to
# its own shape.
#
# So: teach the GRAMMAR of a finding, never its content. Anything resembling this
# codebase — its languages, its widgets, its bugs — belongs in a comment like this
# one, which documents the code, and never in the text handed to the model.
# There is no mechanism enforcing this; it is a rule, and rules get broken. If it
# breaks again the tell is the same: the reviewer keeps finding one kind of thing.
_REVIEW_MESSAGE = (
    "JOB: REVIEW. Below is the DIFF this turn produced — the actual code. Every "
    "other job you do reads the worker's ACCOUNT of its work; this one reads the "
    "work. Judge the CHANGE, not the process.\n\n"
    "Ask these five questions. Each should send you looking for something you would "
    "not otherwise have looked for. Answer them about THIS change — do not import "
    "an example from elsewhere.\n\n"
    "1. WHO USES THIS, AND ON WHAT DATA? Do not assume — derive it from THIS project: "
    "its knowledge base, its docs, the language and shape of the task itself, the "
    "data its tests do NOT use. Then run the change against that reality rather than "
    "against the tidy inputs it was written for.\n"
    "2. WHAT AXES DOES THE INPUT HAVE, AND WHICH DO ALL THE TESTS HOLD CONSTANT? "
    "Count dimensions, not tests. Twenty tests that vary one axis and freeze four "
    "others are one test. Name the frozen axis.\n"
    "3. FOR EVERY PATH THAT YIELDS NOTHING, LESS, OR SOMETHING PARTIAL — WHAT DOES "
    "THE USER SEE? Trace it to what appears on screen or in the record. If the "
    "honest answer is 'nothing happens', that IS the defect.\n"
    "4. DOES THE GUARD MATCH THE FAILURE? The condition the code CHECKS and the "
    "condition under which it BREAKS are frequently not the same one. Find both and "
    "compare them.\n"
    "5. WHAT IS IN THIS DIFF THAT NOBODY ASKED FOR? Say whether each such thing was "
    "a decision or a drift — and whether the worker appears to know which.\n\n"
    "DISCIPLINE.\n"
    "- A finding MUST be falsifiable: name a CONCRETE input, the WRONG output it "
    "produces, and why that is wrong. The form is `<input> -> <what actually "
    "happens>: <why it is wrong>`. A sentence that cannot be checked — 'consider "
    "improving X', 'this could be more robust' — is not a finding; it teaches the "
    "worker to ignore you, which costs more than saying nothing.\n"
    "- Do NOT guess. You can read every file in the stand: read the code and trace "
    "the value by hand. If you cannot establish the concrete case, leave it out.\n"
    "- At most THREE findings, worst first. A long list is triaged as noise.\n"
    "- NO FINDINGS is a real, common, cheap answer. Say it whenever the change is "
    "sound. A reviewer who always finds something is a reviewer nobody believes.\n\n"
    "Reply with EITHER a first line of exactly `NO FINDINGS`, OR a first line "
    "starting `STEER:` followed by the findings.\n\n--- diff ---\n{diff}"
)


def parse_review(raw: str) -> str:
    """Parse a REVIEW reply into a correction, or "" when the change is sound.

    Unlike :func:`parse_watch` this keeps the FOLLOWING lines too: a watch steer is
    one instruction, while a review legitimately carries up to three findings, each
    with its input and its wrong output. Flattening that to one line would strip the
    reproduction case, which is the only part that makes a finding actionable.

    Fails toward SILENCE on anything unrecognised — an unparseable review must never
    become an invented defect.
    """
    return _classify_reply(raw, clean_opener="NO FINDINGS", keep_rest=True)[1]


_TRIAGE_ACTIONS = ("approve", "reject", "escalate")
# What stands between the verdict keyword and its reason: the rest of an
# inflected keyword ("APPROVED", "REJECTED") and the separator the reply used.
_TRIAGE_LEAD = re.compile(r"^[A-Za-z]*[\s:—–-]*")


def parse_plan_triage(raw: str) -> PlanVerdict:
    """Parse the mentor's TRIAGE reply into a :class:`PlanVerdict`.

    First non-empty line carries the verdict keyword (APPROVE / REJECT / ESCALATE);
    the reason is the text after the keyword and its separator (or the following
    lines). Only the separator is stripped: the prompt asks for ``APPROVE — …``,
    and a colon INSIDE the explanation is part of it. An unrecognised reply
    ESCALATES — fail toward the human, never silently auto-approve an
    unparseable verdict.
    """
    text = (raw or "").strip()
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    up = line.upper()
    for action in _TRIAGE_ACTIONS:
        if up.startswith(action.upper()):
            reason = _TRIAGE_LEAD.sub("", line[len(action):], count=1)
            if not reason:
                reason = "\n".join(text.splitlines()[1:]).strip()
            return PlanVerdict(action, reason)
    return PlanVerdict(
        "escalate", text or "Mentor verdict was unclear — please review the plan.",
    )


# Cap the trajectory we send the mentor per evaluation (drop oldest beyond this).
_MAX_TRAJECTORY_CHARS = 16_000
# Cap a single tool-input rendering so one huge arg can't dominate the prompt.
_MAX_INPUT_CHARS = 800
# A mentor turn is NOT on the worker's critical path (watch runs in the background;
# triage waits on the worker's ExitPlanMode, which blocks indefinitely by design).
# This is only a generous backstop against a genuinely hung mentor process.
_ASK_TIMEOUT_SECONDS = 600.0


# The closing gate is worth a second and third try; the worker is already done
# and nothing else will judge the finished turn.
_FINAL_ATTEMPTS = 3
_FINAL_RETRY_DELAY_S = 5.0

_JOB_MARKERS = ("AUGMENT", "TRIAGE", "WATCH", "REVIEW", "FINAL")


def _job_of(message: str) -> str:
    """Which job this message is, read from its own ``JOB:`` marker.

    Derived from the message rather than passed in by each caller: a parameter is
    a second place to keep in sync, and the marker is already load-bearing — the
    mentor itself branches on it.
    """
    head = message[:200].upper()
    return next((j for j in _JOB_MARKERS if f"JOB: {j}" in head), "unknown")


def _verdict_of(text: str) -> str:
    """The mentor's answer in one word, for the log.

    Not the answer itself: a steer can be paragraphs, and a log line that carries
    them is a log line nobody reads. The full text reaches the worker as a note
    and the reader as a chat row — the log only has to say WHICH way it went.
    """
    first = next((ln.strip().upper() for ln in (text or "").splitlines() if ln.strip()), "")
    # Every job's opener, INCLUDING AUGMENT's — `other` is the log's only signal for
    # "answered past the grammar", so a marker missing from this tuple turns that signal
    # into noise for the job it belongs to.
    #
    # `MUTATES` was missing, and AUGMENT runs on every turn: a perfectly compliant augment
    # reply logged `other` exactly like a prose one, so a count of `other` across jobs was
    # dominated by replies that were correct. The instrument erred toward "the grammar is
    # broken" — the direction that reads as diligence and therefore is not re-checked
    # (AF-149 / AF-150 both name this line as what their number comes from).
    for token in (
        "MUTATES", "STEER", "NO FINDINGS", "ON-TRACK", "APPROVE", "REJECT", "ESCALATE",
    ):
        if first.startswith(token):
            return token.lower().replace(" ", "-")
    return "other"


class MentorSession:
    """Persistent mentor conversation for one TASK (survives across turns).

    Every mentor turn RESUMES the same ``claude`` session, so the mentor carries
    the user's messages + its own observations forward. A lock serialises turns —
    two concurrent ``--resume`` of one conversation would collide.
    """

    def __init__(self, ask: MentorAsk, *, task_id: str = "") -> None:
        self._ask = ask
        self._session_id = ""
        self._lock = asyncio.Lock()
        # Stamped on every log line. One agent serves many tasks and the journal
        # interleaves them, so a supervision line without it can be READ but not
        # ATTRIBUTED — which is the same as not having it when you are chasing one
        # task's behaviour.
        self._task_id = task_id

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def task_id(self) -> str:
        """Which task this conversation belongs to.

        Public because the supervisor logs about the session's replies too, and a
        supervision line without it can be READ but not ATTRIBUTED — one agent serves
        many tasks and the journal interleaves them.
        """
        return self._task_id

    async def ask(self, message: str, *, timeout: float = _ASK_TIMEOUT_SECONDS) -> str:
        """Run one resumed mentor turn and return its text. Raises ``TimeoutError``
        on the hang backstop, ``MentorTurnError`` when the reply is not an answer,
        and propagates any underlying failure — callers decide how to fail (watch →
        silent, triage → escalate, augment → retry then halt).

        Every job goes through here, so this is where supervision becomes
        observable. It used not to be: the journal carried the mentor's entire
        system prompt on every invocation — thousands of characters, repeated —
        and still could not answer "did the review run?", because the JOB marker
        travels on stdin and never reached a log line. Enormous and uninformative
        at once. Logging at the single choke point means a job added later cannot
        forget to announce itself.
        """
        job = _job_of(message)
        started = time.monotonic()
        async with self._lock:
            try:
                text, new_sid = await asyncio.wait_for(
                    self._ask(self._session_id, message), timeout=timeout,
                )
            except Exception as exc:
                logger.warning(
                    "mentor: job failed",
                    task_id=self._task_id, job=job, error=type(exc).__name__,
                    elapsed_s=round(time.monotonic() - started, 1),
                )
                raise
            if new_sid:
                self._session_id = new_sid
            # A reply that is not an ANSWER fails here, at the one point every job passes
            # through, rather than at five parsers with five different tolerances. The session
            # id is kept first: the conversation DID advance, and dropping the id would make
            # the next turn start a new mentor without the task's context.
            #
            # Both shapes were previously indistinguishable from a clean verdict. An empty
            # reply parsed to "no notes" / no steer; a refusal parsed the same way for WATCH
            # and REVIEW, and became the notes themselves for AUGMENT — text the WORKER then
            # acts on. Neither could be seen in the log either: `verdict=other` is what an
            # unparseable answer and a refusal both printed.
            unusable = unusable_reason(text)
            if unusable:
                logger.warning(
                    "mentor: job unusable",
                    task_id=self._task_id, job=job, reason=unusable,
                    elapsed_s=round(time.monotonic() - started, 1),
                )
                raise MentorTurnError(unusable)
            logger.info(
                "mentor: job answered",
                task_id=self._task_id,
                job=job,
                verdict=_verdict_of(text),
                elapsed_s=round(time.monotonic() - started, 1),
            )
            return text

    def skipped(self, job: str, reason: str) -> None:
        """Announce a job that was NOT run, and why.

        Without this the log is ambiguous in exactly the way it was built to fix:
        a job that ran and found nothing and a job that never ran both produce no
        line. "Was there no review, or was there nothing to review?" is the first
        question a reader asks, and silence answers neither.
        """
        logger.info("mentor: job skipped", task_id=self._task_id, job=job, reason=reason)


class MentorSupervisor:
    """Per-TURN live supervisor. Owns the per-turn watch state; shares the per-task
    :class:`MentorSession` for memory.

    Lifecycle: ``observe_*`` is called by the worker stream as events arrive (a
    file-write schedules a background evaluation); ``settle`` + ``take_pending_steer``
    are called by the run-prompt handler at the turn boundary to deliver any flagged
    correction to the worker as a message; ``aclose`` stops the evaluator at the end.
    """

    def __init__(self, *, session: MentorSession) -> None:
        self._session = session
        self._trajectory: list[str] = []
        # The latest pending steer correction (set by the background evaluator,
        # consumed by the run-prompt handler at the turn boundary). "" ⇒ nothing.
        self._pending_steer = ""
        # A file-write arrived that the evaluator hasn't judged yet — the eval loop
        # re-runs while this is set, coalescing bursts into one in-flight eval.
        self._dirty = False
        self._eval_task: asyncio.Task[None] | None = None
        # How many WATCH evaluations actually reached a verdict this turn. Lets the
        # run-prompt handler emit a visible "mentor reviewed — no concerns" marker
        # ONLY when the mentor genuinely watched (never claim a review that an empty
        # or hung turn never performed).
        self._watch_evals = 0
        self._offgrammar_evals = 0
        # AF-149. `mutates=False` is not a neutral default: it switches the whole
        # turn-boundary supervision block OFF (run_prompt: plan mode at ~:1402, the
        # steer loop / final_review / the UNCHECKED rows at ~:1622). So an AUGMENT
        # reply nobody could read silently disables the machinery that exists to say
        # a turn went unsupervised — the declaration is gated behind the flag the
        # unread reply itself sets. Remembered here so the turn can say so.
        self._augment_unread = False
        self._final_error = ""
        # Whether the worker consulted the AI Council knowledge graph this turn
        # (any ``mcp__ai-council__*`` tool). The WATCH uses this to enforce the
        # "Actively use AI Council MCP tools" convention: a worker that EDITS code
        # having only Read/Grep'd skipped the project's primary interface.
        self._used_knowledge_tool = False
        # Whether the turn wrote knowledge BACK (``store_knowledge``). A turn that
        # changed code and persisted nothing leaves the base poorer than the MUST
        # ``every-code-interaction-must-feed-the-knowledge-base`` requires; the
        # FINAL gate reads this rather than trusting the closing prose.
        self._fed_knowledge_base = False
        # Latest result of the PROJECT'S OWN quality gate, run by the agent (not
        # the worker) at the turn boundary: ``(command, exit_code, output_tail)``.
        # None = no gate configured, or the turn changed no code.
        self._quality_gate: tuple[str, int, str] | None = None
        # What the human said to the worker DURING this turn, verbatim and in
        # order. The mentor supervises the worker; it does not supervise the
        # human, so these are standing instructions it judges against — never
        # something to steer away from.
        self._human_directives: list[str] = []

    # -- observation (cheap, no LLM) ------------------------------------- #

    def observe_tool_use(self, tool_name: str) -> None:
        """Record a worker tool call.

        Knowledge-graph tools (``mcp__ai-council__*`` — brief_me_on / find_usages /
        explore_entity / check_conventions_before_editing / list_knowledge …) mark
        that the worker consulted the graph and surface in the trajectory so the
        WATCH can see WHEN it was consulted relative to edits. ``store_knowledge``
        additionally records that the turn fed the knowledge base back, which the
        FINAL gate requires of a code-changing turn.

        A SUB-AGENT spawn is the one non-write call that triggers an evaluation on
        its own. Delegating to an agent team violates a MUST convention
        (``task-execution-three-responsibilities-done-solo``) and is invisible to a
        write-triggered watch: observed live 2026-07-27, a worker spawned three
        sub-agents in a plan-mode turn that produced no writes at all, so no eval
        ever ran and the mentor never saw it — even though its own AUGMENT notes
        had forbidden exactly that in the same turn.
        """
        if not isinstance(tool_name, str):
            return
        if tool_name.startswith("mcp__ai-council__"):
            self._used_knowledge_tool = True
            if tool_name == "mcp__ai-council__store_knowledge":
                self._fed_knowledge_base = True
            self._append(f"[knowledge] {tool_name}")
        elif is_subagent_tool(tool_name):
            self._append(f"[subagent] {tool_name}")
            self._dirty = True
            self._schedule_eval()

    def observe_reasoning(self, text: str) -> None:
        """Record a chunk of the worker's reasoning (text/thinking). Does NOT
        trigger an evaluation on its own — replies are context for the next
        file-write evaluation, not a steer trigger (steering pure replies is what
        drove simple turns into runaways)."""
        if text and text.strip():
            self._append(f"[reasoning] {text.strip()}")

    def observe_file_write(self, tool_name: str, tool_input: dict) -> None:
        """Record a file-write the worker just made and schedule a background
        evaluation of the trajectory so far."""
        self._append(f"[write] {tool_name} {self._brief_input(tool_input)}")
        self._dirty = True
        self._schedule_eval()

    @property
    def changed_code(self) -> bool:
        """Whether the worker wrote a project file this turn.

        The turn-end quality gate keys on this: running a lint/test suite after a
        pure Q&A turn costs minutes and proves nothing.
        """
        return any(line.startswith("[write] ") for line in self._trajectory)


    def record_quality_gate(
        self, command: str, exit_code: int, output_tail: str,
    ) -> None:
        """Record the PROJECT'S OWN gate result, run by the agent at the turn
        boundary. FINAL reads this as an observed fact — the worker's claim that
        "lint passed" is not evidence, and a gate it weakened or never ran leaves
        no trace in the trajectory at all."""
        self._quality_gate = (command, exit_code, output_tail)

    # -- steer delivery (read at the turn boundary) --------------------- #

    def observe_human_directive(self, content: str) -> None:
        """Record that the human spoke to the worker mid-turn.

        Two effects, and the second is the one that matters.

        It goes into the trajectory, so every later WATCH / REVIEW / FINAL job
        reads it and judges the worker against what the human actually asked —
        without this the mentor keeps grading against the original brief and
        reports the worker as off-track for doing what it was just told.

        And it DROPS any pending steer. That correction was formed while the
        mentor was looking at the work as it stood before the human spoke; the
        human has since redirected it. Delivering the stale steer afterwards
        would have the supervisor argue with the person it works for, and it
        would reach the worker as if it carried the same weight.
        """
        content = content.strip()
        if not content:
            return
        self._human_directives.append(content)
        self._append(
            f"[human → worker, mid-turn] {content}",
        )
        self._pending_steer = ""

    @property
    def human_directives(self) -> tuple[str, ...]:
        """What the human said mid-turn, in order (diagnostics + tests)."""
        return tuple(self._human_directives)

    @property
    def pending_steer(self) -> str:
        """The steer correction not yet delivered (non-blocking read)."""
        return self._pending_steer

    def take_pending_steer(self) -> str:
        """Return the pending steer and clear it (consume-once)."""
        steer = self._pending_steer
        self._pending_steer = ""
        return steer

    @property
    def final_error(self) -> str:
        """Why the closing review never happened — empty when it did.

        Read by the handler so a failed gate is reported rather than looking like
        an approving silence.
        """
        return self._final_error

    def _count_eval(self, kind: str, job: str) -> None:
        """File one completed eval into the bucket its reply actually earned.

        Three buckets, not two, and the third is the point: a reply the job's own
        grammar does not recognise is neither supervision nor a failure. Counting it
        as supervision is what let an objection missing its ``STEER:`` prefix close a
        turn as "no concerns" (AF-150); counting it as a failure would be the mirror
        lie, because the mentor DID answer.

        The unreadable one is logged with its first token and its length and never its
        text: a WATCH reply quotes the project's own knowledge base back at the worker.
        """
        if kind == REPLY_OFF_GRAMMAR:
            self._offgrammar_evals += 1
            logger.warning(
                "mentor reply missed its own grammar — not counted as supervision",
                job=job, task_id=self._session.task_id,
            )
            return
        self._watch_evals += 1

    @property
    def watch_eval_count(self) -> int:
        """WATCH/REVIEW/FINAL evaluations that reached a RECOGNISED verdict this turn.

        Zero means the mentor never actually watched anything — no file-writes, every
        eval failed, or every reply came back in a shape this product cannot read. The
        run-prompt handler uses it to avoid claiming a review that did not happen, so
        it must never include a reply whose meaning was not established.
        """
        return self._watch_evals

    @property
    def augment_reply_unread(self) -> bool:
        """Did THIS turn's AUGMENT reply arrive without its ``MUTATES:`` marker?

        The tolerance itself is unchanged and deliberate: AUGMENT runs on every turn
        and a false refusal would halt one, so the reply is still read as notes and
        the cheaper path is still taken (AF-149). What is NOT acceptable is taking it
        silently — `mutates=False` turns off the plan gate and the whole turn-boundary
        review, so the turn must say that the mentor's answer, not the mentor's
        judgement, is why nothing supervised it.
        """
        return self._augment_unread

    @property
    def offgrammar_eval_count(self) -> int:
        """Evals whose reply the job's grammar did not recognise.

        Rendered rather than merely counted: an unreadable answer that leaves no trace
        is indistinguishable from an approving one, which is the whole defect. It is
        also the measurement AF-149 / AF-150 wanted from a VM journal — reported by the
        product, where a person can see it without a shell on the machine.
        """
        return self._offgrammar_evals

    async def settle(self) -> None:
        """Await the in-flight background watch evaluation so ``pending_steer`` is
        current at the turn boundary. No-op when nothing is running."""
        task = self._eval_task
        if task is not None and not task.done():
            with contextlib.suppress(Exception):
                await task

    # -- mentor LLM jobs (via the persistent session) ------------------- #

    async def augment(self, user_request: str) -> tuple[bool, str]:
        """AUGMENT: prime the session with the user's request + load the project's
        relevant conventions/knowledge. Returns ``(task_mutates, notes)``.

        Does NOT swallow failures: a ``TimeoutError`` (hang backstop) or any
        underlying error PROPAGATES to the caller. ``run_prompt`` retries with a
        fresh mentor session and, after exhausting retries, surfaces a visible
        error row + halts the turn — the mentor is a hard dependency and a failure
        must never be silently skipped (the worker must not run unsupervised behind
        the user's back). A fresh retry also re-triggers the runner's on-demand
        OAuth refresh, which clears the common 401-after-idle transient failure."""
        raw = await self._session.ask(_AUGMENT_MESSAGE.format(request=user_request))
        self._augment_unread = not augment_marker_read(raw)
        return parse_augment(raw)

    async def triage_plan(self, plan: str) -> PlanVerdict:
        """TRIAGE: classify a worker PLAN (approve / reject / escalate) via the
        persistent session (full task context). On a genuine failure / hang backstop,
        ESCALATE to the human with an explicit, distinguishable reason — never
        auto-approve a plan the mentor couldn't actually evaluate."""
        try:
            verdict = await self._session.ask(_TRIAGE_MESSAGE.format(plan=plan))
        except TimeoutError:
            logger.warning("mentor plan triage hit the hang backstop — escalating")
            return PlanVerdict(
                "escalate",
                "The mentor could not finish evaluating this plan in time — please "
                "review it manually.",
            )
        except MentorTurnError as exc:
            # Its own branch, not the generic one below, because the human reading this card
            # decides whether to re-run or to review by hand — and "the mentor hit an error"
            # answers neither. A refusal is worth re-running; a silent mentor usually is not.
            logger.warning("mentor plan triage produced no verdict — escalating", reason=str(exc))
            return PlanVerdict(
                "escalate",
                f"The mentor did not judge this plan ({exc}) — please review it manually.",
            )
        except Exception:
            logger.warning(
                "mentor plan triage failed — escalating to human", exc_info=True,
            )
            return PlanVerdict(
                "escalate",
                "The mentor hit an error while evaluating this plan — please review "
                "it manually.",
            )
        return parse_plan_triage(verdict)

    async def final_review(self) -> None:
        """TURN-END outcome gate. Judge the COMPLETE turn — including the worker's
        concluding summary / handoff — against the project's MUST conventions and set
        a steer if the worker is wrapping up while a required verification is unmet or
        punted to the human (or is genuinely blocked but masquerading as done).

        Runs at the turn boundary REGARDLESS of whether any file-write triggered a
        per-write WATCH eval: the write-gated WATCH never judges the concluding prose
        (a "done" that arrives after the last write fires no eval), so a turn that ENDS
        in a handoff would otherwise close unsupervised — the exact gap behind a clean
        implementation being declared "done" with verification dumped on the user.

        Fails toward SILENCE like the WATCH (a supervisor outage must never wedge the
        worker); does NOT clobber a steer a per-write eval already flagged — that one is
        delivered first and the next loop iteration re-reviews.

        If the worker produced NO activity this turn (empty trajectory — the turn
        failed to start, errored before any output, or yielded zero events) there is
        NOTHING to review: return WITHOUT counting an eval, so the handler never emits
        a false 'watched — no concerns' over a turn that never happened."""
        if not self._trajectory:
            return
        trajectory = "\n".join(self._trajectory) + self._final_facts()
        # Retry, because this is the ONE gate that judges the finished turn and a
        # single transient refusal loses it entirely. Observed 2026-08-01 (task
        # 6422e11a): `403 Request not allowed` after 304s, on a session that had
        # already answered AUGMENT, nine WATCHes, a TRIAGE and a REVIEW — a blip,
        # not a dead credential, and it cost the closing verdict on a turn that had
        # skipped its mandatory browser check.
        #
        # Bounded and short: the worker is already finished and waiting on this.
        verdict = None
        last_exc: Exception | None = None
        for attempt in range(_FINAL_ATTEMPTS):
            try:
                verdict = await self._session.ask(
                    _FINAL_MESSAGE.format(trajectory=trajectory),
                )
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — retried, then reported
                last_exc = exc
                if attempt + 1 < _FINAL_ATTEMPTS:
                    logger.warning(
                        "mentor final review failed — retrying",
                        attempt=attempt + 1, error=str(exc),
                    )
                    await asyncio.sleep(_FINAL_RETRY_DELAY_S * (attempt + 1))
        if verdict is None:
            # Fail toward silence for the WORKER — it is done, and wedging it on a
            # supervisor outage helps nobody. NOT toward silence for the READER: a
            # supervision loop that visibly opens and never visibly closes is the
            # state that makes a user stop trusting it. The caller turns this into
            # a message.
            self._final_error = str(last_exc or "unknown error")
            logger.warning(
                "mentor final review failed after retries",
                error=self._final_error,
            )
            return
        self._count_eval(watch_reply_kind(verdict), "FINAL")
        steer = parse_watch(verdict)
        if steer and not self._pending_steer:
            self._pending_steer = steer

    @property
    def has_pending_steer(self) -> bool:
        """Whether a correction is already waiting to be delivered.

        Lets the caller skip the process gate when the code review has already
        found something: two steers in one round would only be delivered one at a
        time anyway, and the second would arrive judging a turn that no longer
        exists.
        """
        return bool(self._pending_steer)

    async def review_changes(self, diff: str) -> None:
        """Review the turn's DIFF and turn any findings into a pending steer.

        Runs BEFORE the outcome gate: a defect in the code outranks a question about
        process, and a finding delivered while the worker is still in the turn is one
        it can act on rather than argue with.

        Fails toward SILENCE, like the watch — a supervisor outage must not wedge the
        worker, and an unparseable reply must not become an invented defect. Does not
        clobber a steer the per-write eval already raised: that one is delivered
        first and this review re-runs on the next loop iteration.
        """
        if not diff.strip():
            self._session.skipped("REVIEW", "no diff to review")
            return
        if self._pending_steer:
            self._session.skipped("REVIEW", "a correction is already pending")
            return
        try:
            verdict = await self._session.ask(
                _REVIEW_MESSAGE.format(diff=diff),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("mentor code review failed — staying silent", exc_info=True)
            return
        self._count_eval(review_reply_kind(verdict), "REVIEW")
        steer = parse_review(verdict)
        if steer and not self._pending_steer:
            self._pending_steer = steer

    async def aclose(self) -> None:
        """Stop the background evaluator at turn end (idempotent)."""
        task = self._eval_task
        self._eval_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task

    # -- internals ------------------------------------------------------ #

    def _final_facts(self) -> str:
        """Cheap, non-LLM facts appended to the FINAL trajectory.

        The mentor could in principle scan the trajectory for these, but "did the
        turn change code and never write knowledge back?" is a mechanical question,
        and asking the model to derive it from a long transcript is how a MUST
        convention quietly stops being enforced. Stating it plainly costs nothing
        and cannot be missed.
        """
        human = [
            "\n\n--- the human spoke to the worker DURING this turn ---",
            "These are instructions from the person you work for, not the "
            "worker's opinions. They OUTRANK the original brief where they "
            "conflict, and a worker following them is on-track by definition. "
            "Judge the work against them.",
            *(f"[human] {d}" for d in self._human_directives),
        ] if self._human_directives else []
        if not self.changed_code:
            # Still worth stating: a pure-Q&A turn the human redirected is a
            # turn whose brief changed, and a FINAL that never sees the
            # redirection grades against a question nobody is asking any more.
            return "\n".join(human)
        fed = "YES" if self._fed_knowledge_base else "NO"
        lines = [
            *human,
            "\n\n--- observed facts (not the worker's claims) ---",
            "[fact] this turn CHANGED code (file-writes present)",
            f"[fact] mcp__ai-council__store_knowledge called this turn: {fed}",
        ]
        if self._quality_gate is None:
            lines.append(
                "[fact] the project's own quality gate: NOT CONFIGURED for this "
                "task — no automatic evidence either way",
            )
        else:
            command, exit_code, tail = self._quality_gate
            verdict = "GREEN" if exit_code == 0 else f"RED (exit {exit_code})"
            lines.append(
                f"[fact] the project's own quality gate `{command}` was run by "
                f"the agent (not the worker) after this turn: {verdict}",
            )
            if exit_code != 0 and tail:
                lines.append(f"[fact] gate output (tail):\n{tail}")
        return "\n".join(lines)

    def _schedule_eval(self) -> None:
        """Ensure a background evaluator is running. Only one runs at a time; it
        re-evaluates while ``_dirty`` so a burst of writes coalesces into the next
        eval rather than spawning concurrent mentor turns."""
        if self._eval_task is not None and not self._eval_task.done():
            return
        self._eval_task = asyncio.create_task(self._run_eval())

    async def _run_eval(self) -> None:
        """Background loop: judge the trajectory and set ``_pending_steer``. Fails
        toward SILENCE — a supervisor problem must never wedge or misdirect the
        worker."""
        try:
            while self._dirty:
                self._dirty = False
                trajectory = "\n".join(self._trajectory) or "(no activity yet)"
                try:
                    verdict = await self._session.ask(
                        _WATCH_MESSAGE.format(trajectory=trajectory),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning(
                        "mentor watch eval failed — staying silent", exc_info=True,
                    )
                    return
                # Count only evals that reached a verdict — a failed/hung eval above
                # returns without counting, and a reply the grammar does not recognise
                # counts in its OWN bucket — so ``watch_eval_count`` reflects real
                # supervision, not attempts and not unreadable answers.
                self._count_eval(watch_reply_kind(verdict), "WATCH")
                steer = parse_watch(verdict)
                if steer:
                    self._pending_steer = steer
        except asyncio.CancelledError:
            raise

    def _append(self, line: str) -> None:
        self._trajectory.append(line)
        while (
            len(self._trajectory) > 1
            and sum(len(x) for x in self._trajectory) > _MAX_TRAJECTORY_CHARS
        ):
            self._trajectory.pop(0)

    @staticmethod
    def _brief_input(tool_input: dict) -> str:
        import json

        rendered = json.dumps(tool_input, ensure_ascii=False)
        if len(rendered) > _MAX_INPUT_CHARS:
            return rendered[:_MAX_INPUT_CHARS] + "…"
        return rendered


class MentorSupervisorHolder:
    """Per-task slot. Holds the persistent :class:`MentorSession` (memory across
    turns) + the CURRENT turn's :class:`MentorSupervisor`.

    The runner factory injects ``holder.triage_plan`` into the control protocol once;
    ``run_prompt`` builds the session lazily on the first turn (needs provider/
    settings), then sets/clears ``holder.supervisor`` each turn. With no active
    supervisor, ``triage_plan`` returns None (the plain human plan card).
    """

    def __init__(self, acting_as: ActingAs | None = None) -> None:
        self.supervisor: MentorSupervisor | None = None
        # Whom the mentor's own claude acts as: the task's owner (RN-3.1). The dispatcher always
        # says; a holder made without it (tests) leaves the mentor on the turn's MCP config.
        self.acting_as = acting_as
        # Built lazily by run_prompt on the first turn (needs provider/settings),
        # then reused every turn so the mentor conversation persists across the task.
        self.mentor_session: MentorSession | None = None
        # The current turn's way to say on its stream what the mentor is doing; set by
        # run_prompt each turn, beside ``supervisor``.
        self.announce: Callable[[str, str], Awaitable[None]] | None = None

    async def triage_plan(self, plan: str) -> PlanVerdict | None:
        """Triage via the current supervisor. ``None`` when no supervisor is
        attached (the live mentor is off) — the caller falls back to the plain
        human plan card."""
        sup = self.supervisor
        if sup is None:
            return None
        if self.announce is not None:
            await self.announce(TRIAGING, TRIAGING_TEXT)
        return await sup.triage_plan(plan)


def build_mentor_session_ask(  # noqa: PLR0913 — explicit deps beat hidden globals
    *,
    provider: str,
    model: str,
    settings: Any,  # noqa: ANN401 — BridgeSettings, kept loose to avoid a hard import
    acting_as: ActingAs,
    project_path: str,
    system_prompt: str = DEFAULT_MENTOR_LIVE_SYSTEM_PROMPT,
    runner_builder: Callable[..., tuple[Any, Any]] | None = None,
) -> MentorAsk:
    """Production :data:`MentorAsk` — one RESUMED ``claude -p`` mentor turn per call.

    Threads the mentor's own session id so successive turns ``--resume`` the SAME
    conversation (memory). The mentor runs READ-ONLY (``dev_mode=False`` → MCP +
    Read/Grep + read-only git, no Write/Edit/Bash via the ``--allowedTools``
    whitelist), so it can never mutate. It acts for the task's owner, as ``acting_as`` says:
    their MCP config, their hooks' token (RN-3.1). ``runner_builder`` is injectable for tests.
    """

    async def _ask(resume_session_id: str, message: str) -> tuple[str, str]:
        builder = runner_builder
        if builder is None:
            # Lazy import to keep this module free of a hard runner-factory
            # dependency (and avoid any import cycle).
            from council_agent.runner_factory import build_runner_for_workspace
            builder = build_runner_for_workspace
        runner, _router = builder(
            provider=provider, model=model, settings=settings, log=logger,
            dev_mode=False, process=TaskProcess(environment=acting_as.environment),
        )
        parts: list[str] = []
        new_sid = resume_session_id
        error_msg = ""
        async for msg in runner.run_turn(
            message=message,
            project_path=project_path,
            session_id=resume_session_id or None,
            mcp_config_path=acting_as.mcp_config_path,
            system_prompt_override=system_prompt,
        ):
            if not isinstance(msg, dict):
                continue
            mtype = msg.get("type")
            if mtype == "text_delta":
                chunk = msg.get("text", "")
                if isinstance(chunk, str):
                    parts.append(chunk)
            elif mtype in ("session_started", "turn_complete"):
                sid = msg.get("session_id")
                if isinstance(sid, str) and sid:
                    new_sid = sid
            elif mtype == "error":
                # Capture an error frame (e.g. a 401 auth failure). The mentor is a
                # HARD dependency: a turn that errors must NOT be returned as empty
                # text — that masquerades as "no notes" and lets the worker run on a
                # raw, un-augmented prompt behind the user's back (the exact failure
                # this fixes). The error is re-raised below.
                em = msg.get("message")
                error_msg = em if isinstance(em, str) and em else "mentor turn errored"
        text = "".join(parts).strip()
        # Errored with no usable output → FAIL LOUD so each caller's policy applies:
        # augment retries then HALTS the turn, triage ESCALATES, watch stays SILENT.
        # A turn that still produced text despite a transient frame counts as success.
        #
        # Only the ERROR-FRAME case is decided here, because only here is the frame visible.
        # Text that arrived but is not an answer — empty, or a refusal — is judged one layer
        # up in ``MentorSession.ask``, where every job passes and no new job can forget it.
        if error_msg and not text:
            raise MentorTurnError(error_msg)
        return text, new_sid

    return _ask
