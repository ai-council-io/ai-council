"""Unit tests for the live mentor (persistent session + background watch + steer)."""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from council_agent import mentor_supervisor
from council_agent.mentor_supervisor import (
    _AUGMENT_MESSAGE,
    _FINAL_MESSAGE,
    _TRIAGE_MESSAGE,
    _WATCH_MESSAGE,
    DEFAULT_MENTOR_LIVE_SYSTEM_PROMPT,
    MentorSession,
    MentorSupervisor,
    MentorSupervisorHolder,
    MentorTurnError,
    PlanVerdict,
    build_mentor_session_ask,
    parse_augment,
    parse_plan_triage,
    parse_review,
    parse_watch,
    review_reply_kind,
    watch_reply_kind,
)
from council_agent.task_identity import ActingAs

# --- parsers ---------------------------------------------------------------- #


@pytest.mark.parametrize(("raw", "mutates", "notes"), [
    ("MUTATES: yes\n- use the grpc helper\n- write tests", True,
     "- use the grpc helper\n- write tests"),
    ("MUTATES: no\nNONE", False, "NONE"),
    ("MUTATES: no", False, ""),
    ("MUTATES: YES", True, ""),
    ("  mutates: Yes \n- bullet", True, "- bullet"),  # case/space tolerant
    ("- notes with no marker", False, "- notes with no marker"),  # default
    ("", False, ""),
])
def test_parse_augment(raw: str, mutates: bool, notes: str) -> None:
    assert parse_augment(raw) == (mutates, notes)


@pytest.mark.parametrize(("raw", "steer"), [
    ("ON-TRACK", ""),
    ("on-track", ""),
    ("", ""),
    ("blah blah, looks fine", ""),               # unrecognised → silent
    ("STEER: use the shared helper", "use the shared helper"),
    ("steer - roll back foo.py", "roll back foo.py"),  # case + dash tolerant
    ("STEER: do X\n(more detail)", "do X"),      # first line carries the steer
])
def test_parse_watch(raw: str, steer: str) -> None:
    assert parse_watch(raw) == steer


def test_live_system_prompt_grounds_in_mcp_and_stays_quiet() -> None:
    p = DEFAULT_MENTOR_LIVE_SYSTEM_PROMPT
    assert "MCP" in p
    assert "silent" in p.lower()           # default to silence
    assert "list_conventions" in p          # grounds judgements in real conventions


# --- bug-fix discipline: reproduce-first + reject proxy verification --------- #
# The four message contracts must FORCE the discipline the two prior diff-viewer
# fixes lacked: observe the real failing case before fixing, and verify the
# SAME real case after — never a synthetic / idealized / hardcoded stand-in.


def test_system_prompt_demands_reproduce_then_verify_for_bug_fixes() -> None:
    p = DEFAULT_MENTOR_LIVE_SYSTEM_PROMPT.lower()
    assert "bug fix" in p
    assert "reproduce" in p                 # observe the real failing case first
    assert "synthetic" in p                 # a stand-in is NOT proof


def test_augment_message_requires_bug_fix_acceptance_contract() -> None:
    m = _AUGMENT_MESSAGE
    assert "BUG FIX" in m
    assert "Bug-fix acceptance contract" in m
    assert "REPRODUCE" in m                 # before editing, reproduce the real case
    assert "REAL artifact" in m
    # A bug-fix request can never collapse to the cheap "NONE" path.
    assert "NEVER 'NONE'" in m


def test_watch_message_steers_on_fix_built_on_an_unobserved_assumption() -> None:
    m = _WATCH_MESSAGE
    assert "BUG FIX" in m
    assert "HINGES" in m                    # a fix keyed on a single value / label / flag
    assert "OBSERVED" in m
    assert "REPRODUCE" in m


def test_triage_message_rejects_bug_fix_plan_that_skips_reproduction() -> None:
    m = _TRIAGE_MESSAGE
    assert "BUG FIX" in m
    assert "REPRODUCES" in m
    assert "ASSUMED cause" in m
    # The closing rubric names the new reject reason explicitly.
    assert "skips reproduction" in m


def test_final_message_rejects_proxy_verification() -> None:
    m = _FINAL_MESSAGE
    # The verified-ONLY-against-the-real-case clause + the explicit proxy list.
    assert "USER'S ACTUAL reported case" in m
    assert "SYNTHETIC harness" in m
    assert "HARDCODED" in m
    assert "PROXIES" in m
    # The real-case check is genuinely available to the worker — no excuse.
    assert "mcp__playwright__" in m
    # The blocked branch is preserved (a true blocker → declare BLOCKED, not done).
    assert "BLOCKED" in m


def test_final_message_rejects_a_hand_started_dev_server_and_stubbed_endpoints() -> None:
    """The gap that let a "verified in a real browser" claim through.

    Live 2026-07-27: the worker rejected the compose stack as "very heavy", ran
    `pnpm dev` by hand and stubbed the license/auth/projects/vms endpoints with
    Playwright route interception — then declared done. FINAL judged that turn and
    returned ON-TRACK, because its own text named a dev server as an acceptable
    route to a real-case check while two MUST conventions forbid exactly that.
    """
    m = _FINAL_MESSAGE
    # The forbidden substitutes, by the names a worker would actually reach for.
    for token in ("pnpm/npm run dev", "vite", "uvicorn", "STUBBED", "page.route"):
        assert token in m, token
    # Named for what it is, so a browser screenshot cannot launder it.
    assert "SYNTHETIC HARNESS wearing a browser" in m
    # The sanctioned path is named, so the steer is actionable.
    assert "workspace-env up" in m
    # "Too slow" obliges the worker to ASK, not to substitute silently.
    assert "SURFACE that cost to the user and ASK" in m
    # The old, misleading licence is gone.
    assert "plus start_dev_server, so a real-case check" not in m


def test_final_message_requires_a_code_changing_turn_to_feed_the_knowledge_base() -> None:
    m = _FINAL_MESSAGE
    assert "mcp__ai-council__store_knowledge" in m
    assert "leaving the knowledge base no richer" in m
    assert "feed the knowledge base" in m


def test_watch_message_treats_sub_agent_delegation_as_divergence() -> None:
    m = _WATCH_MESSAGE
    assert "[subagent]" in m
    assert "solo" in m
    assert "agent team" in m


def test_augment_message_gives_stand_relative_paths_not_graph_fqns() -> None:
    """A path carrying the graph's repo segment does not exist on disk; the worker
    burned ~6 blind searches on one (live 2026-07-27)."""
    m = _AUGMENT_MESSAGE
    assert "REPOSITORY segment" in m
    assert "stand ROOT" in m
    assert "strip that segment" in m


@pytest.mark.asyncio
async def test_augment_carries_bug_fix_contract_into_worker_notes() -> None:
    # End-to-end of the plumbing: whatever contract the mentor emits for a bug fix
    # flows back as the worker's guidance notes (run_prompt prepends them to the brief).
    contract = (
        "MUTATES: yes\nBug-fix acceptance contract: (1) reproduce the reported failure "
        "on the real file and record the actual change_type; (2) re-verify the same case."
    )
    sup = MentorSupervisor(session=_session(augment=contract))
    mutates, notes = await sup.augment("the diff opens new files in split, not unified")
    assert mutates is True
    assert "Bug-fix acceptance contract" in notes


@pytest.mark.asyncio
async def test_final_review_steers_on_synthetic_harness_verification() -> None:
    # The exact prior failure: the worker "confirmed in a real browser" but drove a
    # synthetic harness with hardcoded inputs. The FINAL gate must bounce it back to
    # the user's real reported case.
    sup = MentorSupervisor(session=_session(
        final="STEER: re-verify against the user's real task diff end-to-end, "
        "not the diff-verify.html harness with a hardcoded change_type",
    ))
    sup.observe_reasoning(
        "Done — confirmed in a real browser via my diff-verify.html harness "
        "(change_type hardcoded to ADDED).",
    )
    await sup.final_review()
    assert sup.pending_steer.startswith("re-verify against the user's real task diff")
    assert sup.watch_eval_count == 1


@pytest.mark.asyncio
async def test_triage_rejects_no_repro_bug_fix_plan() -> None:
    sup = MentorSupervisor(session=_session(
        triage="REJECT: reproduce the reported failure on the real file and read the "
        "actual change_type before keying the fix on ADDED",
    ))
    verdict = await sup.triage_plan("force unified whenever change_type == ADDED")
    assert verdict.action == "reject"
    assert "reproduce" in verdict.reason.lower()


@pytest.mark.parametrize(("raw", "action", "reason_has"), [
    ("APPROVE", "approve", ""),
    ("APPROVE — looks good", "approve", ""),
    ("REJECT: add a failing test first", "reject", "failing test"),
    ("ESCALATE: which database is a product call", "escalate", "product call"),
    ("weird unparseable output", "escalate", ""),  # fail toward the human
    ("", "escalate", ""),
])
def test_parse_plan_triage(raw: str, action: str, reason_has: str) -> None:
    verdict = parse_plan_triage(raw)
    assert verdict.action == action
    if reason_has:
        assert reason_has in verdict.reason


def test_parse_plan_triage_reason_from_following_lines() -> None:
    verdict = parse_plan_triage("REJECT\nuse the shared helper, not a new one")
    assert verdict.action == "reject"
    assert "shared helper" in verdict.reason


@pytest.mark.parametrize("separator", [" — ", ": ", " - ", " – ", " —: "])
def test_parse_plan_triage_keeps_the_whole_reason_when_it_contains_a_colon(
    separator: str,
) -> None:
    # The shape of the reply task 6a5c67d4 actually got (2026-11-16): the
    # explanation follows an em dash and carries a colon of its own. Splitting
    # at the first colon showed the reader a reason that began mid-sentence.
    reason = (
        "The plan reproduces the defect first: the vitest run on the unmodified "
        "tree, then the real stand task."
    )
    verdict = parse_plan_triage(f"APPROVE{separator}{reason}")
    assert verdict.action == "approve"
    assert verdict.reason == reason


def test_parse_plan_triage_reads_an_inflected_keyword() -> None:
    verdict = parse_plan_triage("REJECTED: add a failing test first")
    assert verdict.action == "reject"
    assert verdict.reason == "add a failing test first"


# --- MentorSession (resume threading) --------------------------------------- #


def _ask_recording(record: list[tuple[str, str]], *, reply: str = "ok", sid: str = "sid-1"):  # noqa: ANN202
    async def _ask(session_id: str, message: str) -> tuple[str, str]:
        record.append((session_id, message))
        return reply, sid
    return _ask


@pytest.mark.asyncio
async def test_mentor_session_threads_resume_id() -> None:
    record: list[tuple[str, str]] = []
    session = MentorSession(_ask_recording(record, sid="sid-99"))
    assert session.session_id == ""
    await session.ask("first")
    # The first call started fresh ("") and captured the id.
    assert record[0][0] == ""
    assert session.session_id == "sid-99"
    # The second call RESUMES with the captured id (memory).
    await session.ask("second")
    assert record[1][0] == "sid-99"


@pytest.mark.asyncio
async def test_mentor_session_timeout_propagates() -> None:
    async def _slow(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        await asyncio.sleep(10)
        return "late", "s"

    session = MentorSession(_slow)
    with pytest.raises(TimeoutError):
        await session.ask("x", timeout=0.02)


# --- MentorSupervisor: augment + watch + steer ------------------------------ #


def _session(*, augment: str = "MUTATES: no\nNONE", watch: str = "ON-TRACK",
             triage: str = "APPROVE", final: str = "ON-TRACK",
             sid: str = "sess-1"):  # noqa: ANN202
    async def _ask(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        if "JOB: AUGMENT" in message:
            reply = augment
        elif "JOB: WATCH" in message:
            reply = watch
        elif "JOB: TRIAGE" in message:
            reply = triage
        elif "JOB: FINAL" in message:
            reply = final
        else:
            reply = ""
        return reply, sid
    return MentorSession(_ask)


@pytest.mark.asyncio
async def test_augment_returns_mutates_and_notes() -> None:
    sup = MentorSupervisor(session=_session(augment="MUTATES: yes\n- use the helper"))
    mutates, notes = await sup.augment("add a feature")
    assert mutates is True
    assert "use the helper" in notes


@pytest.mark.asyncio
async def test_augment_propagates_failure() -> None:
    # The mentor is a HARD dependency: augment must NOT swallow a failure (the old
    # fail-open returned (False, "") and ran the worker unsupervised + invisibly).
    # It now propagates so run_prompt can retry with a fresh session and, after
    # exhausting retries, surface a visible error + halt the turn.
    async def _boom(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        msg = "mentor down"
        raise RuntimeError(msg)

    sup = MentorSupervisor(session=MentorSession(_boom))
    with pytest.raises(RuntimeError, match="mentor down"):
        await sup.augment("x")


@pytest.mark.asyncio
async def test_file_write_schedules_eval_and_sets_steer() -> None:
    sup = MentorSupervisor(session=_session(watch="STEER: use the shared helper"))
    assert sup.pending_steer == ""
    sup.observe_file_write("Write", {"file_path": "x.py"})
    await sup.settle()  # await the background watch eval
    assert sup.pending_steer == "use the shared helper"


@pytest.mark.asyncio
async def test_reasoning_does_not_trigger_eval() -> None:
    sup = MentorSupervisor(session=_session(watch="STEER: nope"))
    sup.observe_reasoning("I'll add a brand-new gateway helper")
    # No file-write → no background eval → no steer (replies are context only).
    await sup.settle()
    assert sup.pending_steer == ""


def test_observe_tool_use_tracks_knowledge_graph_calls() -> None:
    # B: the WATCH must know whether the worker consulted the AI Council knowledge
    # graph. Only mcp__ai-council__* tools flip the flag + land in the trajectory;
    # Read/Grep/Bash do not (those are exactly the fallback the convention forbids).
    sup = MentorSupervisor(session=_session())
    assert sup._used_knowledge_tool is False  # noqa: SLF001
    sup.observe_tool_use("Bash")
    sup.observe_tool_use("Read")
    assert sup._used_knowledge_tool is False  # noqa: SLF001
    assert sup._trajectory == []  # noqa: SLF001 — non-knowledge tools aren't recorded
    sup.observe_tool_use("mcp__ai-council__brief_me_on")
    assert sup._used_knowledge_tool is True  # noqa: SLF001
    assert any("[knowledge] mcp__ai-council__brief_me_on" in t for t in sup._trajectory)  # noqa: SLF001


@pytest.mark.asyncio
async def test_subagent_spawn_schedules_an_eval_and_can_steer() -> None:
    """A sub-agent spawn is the one non-write call the mentor must SEE.

    Live 2026-07-27: the worker spawned three sub-agents in a plan-mode turn that
    produced no file-writes, so the write-gated feed never scheduled an eval and
    the mentor never noticed — even though its own AUGMENT notes had forbidden
    delegation in that same turn (MUST solo execution).
    """
    sup = MentorSupervisor(session=_session(watch="STEER: stop delegating"))
    sup.observe_tool_use("Agent")
    await sup.settle()
    assert sup.pending_steer == "stop delegating"
    assert any("[subagent] Agent" in t for t in sup._trajectory)  # noqa: SLF001


@pytest.mark.asyncio
async def test_legacy_task_spawn_is_also_watched() -> None:
    sup = MentorSupervisor(session=_session(watch="STEER: do it yourself"))
    sup.observe_tool_use("Task")
    await sup.settle()
    assert sup.pending_steer == "do it yourself"


@pytest.mark.asyncio
async def test_ordinary_tools_still_schedule_nothing() -> None:
    """Widening the feed must not start churning the mentor on reads/Bash."""
    sup = MentorSupervisor(session=_session(watch="STEER: never fires"))
    for tool in ("Bash", "Read", "Grep", "Glob", "WebFetch", "TaskOutput", "Agentic"):
        sup.observe_tool_use(tool)
    await sup.settle()
    assert sup.pending_steer == ""
    assert sup._trajectory == []  # noqa: SLF001


def test_store_knowledge_is_tracked_separately_from_lookups() -> None:
    sup = MentorSupervisor(session=_session())
    sup.observe_tool_use("mcp__ai-council__brief_me_on")
    assert sup._used_knowledge_tool is True  # noqa: SLF001
    assert sup._fed_knowledge_base is False  # noqa: SLF001 — reading is not feeding
    sup.observe_tool_use("mcp__ai-council__store_knowledge")
    assert sup._fed_knowledge_base is True  # noqa: SLF001


@pytest.mark.asyncio
async def test_final_review_states_the_knowledge_write_as_an_observed_fact() -> None:
    """"Did this turn feed the KB?" is mechanical — the mentor must not have to
    infer it from a long transcript, or the MUST quietly stops being enforced."""
    seen: list[str] = []

    async def _ask(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        seen.append(message)
        return "ON-TRACK", "sid"

    sup = MentorSupervisor(session=MentorSession(_ask))
    sup.observe_file_write("Write", {"file_path": "x.py"})
    await sup.settle()
    await sup.final_review()
    final = next(m for m in seen if "JOB: FINAL" in m)
    assert "this turn CHANGED code" in final
    assert "store_knowledge called this turn: NO" in final


@pytest.mark.asyncio
async def test_final_review_reports_a_knowledge_write_that_happened() -> None:
    seen: list[str] = []

    async def _ask(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        seen.append(message)
        return "ON-TRACK", "sid"

    sup = MentorSupervisor(session=MentorSession(_ask))
    sup.observe_file_write("Write", {"file_path": "x.py"})
    sup.observe_tool_use("mcp__ai-council__store_knowledge")
    await sup.settle()
    await sup.final_review()
    final = next(m for m in seen if "JOB: FINAL" in m)
    assert "store_knowledge called this turn: YES" in final


@pytest.mark.asyncio
async def test_final_review_omits_the_facts_block_for_a_read_only_turn() -> None:
    """A Q&A turn changed nothing — asserting "no knowledge written" there would
    invite a steer for a rule that does not apply."""
    seen: list[str] = []

    async def _ask(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        seen.append(message)
        return "ON-TRACK", "sid"

    sup = MentorSupervisor(session=MentorSession(_ask))
    sup.observe_reasoning("here is how auth works")
    await sup.final_review()
    final = next(m for m in seen if "JOB: FINAL" in m)
    assert "observed facts" not in final


@pytest.mark.asyncio
async def test_on_track_leaves_no_steer() -> None:
    sup = MentorSupervisor(session=_session(watch="ON-TRACK"))
    sup.observe_file_write("Edit", {"file_path": "x.py"})
    await sup.settle()
    assert sup.pending_steer == ""


@pytest.mark.asyncio
async def test_watch_eval_count_tracks_completed_evals() -> None:
    # The count is the signal run_prompt uses to emit a "mentor reviewed — no
    # concerns" marker only when the mentor genuinely watched. A completed ON-TRACK
    # eval counts; a turn with no file-write performs no eval (count stays 0).
    sup = MentorSupervisor(session=_session(watch="ON-TRACK"))
    assert sup.watch_eval_count == 0
    sup.observe_reasoning("just thinking")  # no write → no eval
    await sup.settle()
    assert sup.watch_eval_count == 0
    sup.observe_file_write("Edit", {"file_path": "x.py"})
    await sup.settle()
    assert sup.watch_eval_count == 1


@pytest.mark.asyncio
async def test_failed_watch_eval_does_not_count() -> None:
    # A watch eval that never reaches a verdict (mentor down) must NOT inflate the
    # count — otherwise run_prompt would claim a review the mentor never performed.
    async def _boom(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        if "JOB: WATCH" in message:
            msg = "watch down"
            raise RuntimeError(msg)
        return "", session_id

    sup = MentorSupervisor(session=MentorSession(_boom))
    sup.observe_file_write("Write", {"file_path": "x.py"})
    await sup.settle()
    assert sup.watch_eval_count == 0
    assert sup.pending_steer == ""  # failed eval fails toward silence


# --- final_review: TURN-END outcome gate ------------------------------------ #
# The write-gated WATCH never judges the worker's CONCLUDING prose (a "done" /
# handoff that arrives after the last file-write triggers no eval). final_review
# judges the COMPLETE turn at the boundary so a "done" that punts a MUST
# verification (e.g. verify-through-containers) to the human is bounced back.


@pytest.mark.asyncio
async def test_final_review_steers_on_done_that_punts_verification() -> None:
    sup = MentorSupervisor(session=_session(
        final="STEER: verify it yourself through the project containers before done",
    ))
    sup.observe_reasoning("Done. Final container verification is left to you.")
    await sup.final_review()
    assert sup.pending_steer.startswith("verify it yourself")
    assert sup.watch_eval_count == 1  # a real review happened


@pytest.mark.asyncio
async def test_final_review_runs_without_any_file_write() -> None:
    # The docker-perms case: the turn ends in a punt with NO file-write, so the
    # write-gated WATCH performed zero evals — yet final_review still judges it.
    sup = MentorSupervisor(session=_session(final="STEER: surface this as BLOCKED, not done"))
    sup.observe_reasoning("I cannot run docker — no permissions; leaving it to you")
    await sup.settle()                  # no write → no per-write eval
    assert sup.watch_eval_count == 0
    await sup.final_review()
    assert "BLOCKED" in sup.pending_steer
    assert sup.watch_eval_count == 1


@pytest.mark.asyncio
async def test_final_review_skips_an_empty_turn() -> None:
    # Regression: a turn where the worker produced NO activity (failed to start /
    # 0 events → empty trajectory) must NOT be "reviewed" — final_review returns
    # without counting, so run_prompt never emits a false "watched — no concerns"
    # over a turn that did not happen.
    sup = MentorSupervisor(session=_session(final="STEER: should never be asked"))
    await sup.final_review()           # nothing observed this turn
    assert sup.pending_steer == ""
    assert sup.watch_eval_count == 0   # no review claimed for a non-turn


@pytest.mark.asyncio
async def test_final_review_on_track_leaves_no_steer_but_counts() -> None:
    sup = MentorSupervisor(session=_session(final="ON-TRACK"))
    sup.observe_reasoning("ran the suite; all green")
    await sup.final_review()
    assert sup.pending_steer == ""
    assert sup.watch_eval_count == 1


@pytest.mark.asyncio
async def test_final_review_preserves_an_existing_per_write_steer() -> None:
    # A clean (ON-TRACK) final review must NOT clear a steer a per-write WATCH
    # already flagged — it is delivered first; the next loop iteration re-reviews.
    sup = MentorSupervisor(session=_session(final="ON-TRACK"))
    sup.observe_reasoning("edited the gateway module")
    sup._pending_steer = "use the shared helper"  # noqa: SLF001
    await sup.final_review()
    assert sup.pending_steer == "use the shared helper"


@pytest.mark.asyncio
async def test_final_review_failure_stays_silent() -> None:
    # A mentor outage at the turn boundary must never wedge the worker (the WATCH
    # path's fail-toward-silence philosophy applies here too).
    async def _boom(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        if "JOB: FINAL" in message:
            msg = "final down"
            raise RuntimeError(msg)
        return "", session_id

    sup = MentorSupervisor(session=MentorSession(_boom))
    sup.observe_reasoning("did some work this turn")  # non-empty → eval is attempted
    await sup.final_review()
    assert sup.pending_steer == ""
    assert sup.watch_eval_count == 0


@pytest.mark.asyncio
async def test_take_pending_steer_consumes_once() -> None:
    sup = MentorSupervisor(session=_session())
    sup._pending_steer = "do X"  # noqa: SLF001
    assert sup.take_pending_steer() == "do X"
    assert sup.pending_steer == ""           # cleared
    assert sup.take_pending_steer() == ""    # consume-once


@pytest.mark.asyncio
async def test_settle_is_noop_without_eval() -> None:
    sup = MentorSupervisor(session=_session())
    await sup.settle()  # nothing scheduled → must not raise
    assert sup.pending_steer == ""


@pytest.mark.asyncio
async def test_aclose_cancels_background_eval() -> None:
    async def _slow_watch(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        await asyncio.sleep(10)
        return "STEER: too late", "s"

    sup = MentorSupervisor(session=MentorSession(_slow_watch))
    sup.observe_file_write("Write", {"file_path": "x.py"})
    task = sup._eval_task  # noqa: SLF001
    assert task is not None
    await sup.aclose()
    assert task.cancelled() or task.done()
    assert sup.pending_steer == ""


# --- MentorSupervisor: plan triage ------------------------------------------ #


@pytest.mark.asyncio
async def test_triage_plan_returns_verdict() -> None:
    sup = MentorSupervisor(session=_session(triage="REJECT: add tests"))
    verdict = await sup.triage_plan("create a module")
    assert isinstance(verdict, PlanVerdict)
    assert verdict.action == "reject"
    assert "add tests" in verdict.reason


@pytest.mark.asyncio
async def test_triage_plan_failure_escalates() -> None:
    async def _boom(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        raise RuntimeError("mentor crashed")

    sup = MentorSupervisor(session=MentorSession(_boom))
    verdict = await sup.triage_plan("do X")
    assert verdict.action == "escalate"  # safe default — never auto-approve on failure
    assert verdict.reason  # explicit reason so a fallback is distinguishable


@pytest.mark.asyncio
async def test_triage_plan_timeout_escalates() -> None:
    async def _timeout(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        raise TimeoutError

    sup = MentorSupervisor(session=MentorSession(_timeout))
    verdict = await sup.triage_plan("do X")
    assert verdict.action == "escalate"
    assert "in time" in verdict.reason.lower()


# --- MentorSupervisorHolder ------------------------------------------------- #


@pytest.mark.asyncio
async def test_holder_triages_none_without_supervisor() -> None:
    holder = MentorSupervisorHolder()
    assert holder.mentor_session is None
    assert await holder.triage_plan("p") is None  # no live mentor → plain human card


@pytest.mark.asyncio
async def test_holder_delegates_triage_to_current_supervisor() -> None:
    holder = MentorSupervisorHolder()
    holder.supervisor = MentorSupervisor(session=_session(triage="APPROVE"))
    verdict = await holder.triage_plan("p")
    assert verdict is not None and verdict.action == "approve"
    holder.supervisor = None  # turn ended
    assert await holder.triage_plan("p") is None


@pytest.mark.asyncio
async def test_holder_announces_the_plan_review_before_the_mentor_reads_it() -> None:
    # The worker waits on ExitPlanMode while the mentor reads the plan; without
    # the announcement that wait streamed nothing and read as the worker working.
    said: list[tuple[str, str]] = []

    async def announce(variant: str, text: str) -> None:
        said.append((variant, text))

    holder = MentorSupervisorHolder()
    holder.announce = announce
    holder.supervisor = MentorSupervisor(session=_session(triage="APPROVE"))
    await holder.triage_plan("p")
    assert [v for v, _ in said] == ["triaging"]


@pytest.mark.asyncio
async def test_holder_announces_nothing_when_no_mentor_will_read_the_plan() -> None:
    said: list[str] = []

    async def announce(variant: str, _text: str) -> None:
        said.append(variant)

    holder = MentorSupervisorHolder()
    holder.announce = announce
    assert await holder.triage_plan("p") is None
    assert said == []


# --- build_mentor_session_ask (production ask, faked runner) ----------------- #


class _FakeRunner:
    """Minimal Runner stub: run_turn yields text + a session_started id, then ends."""

    def __init__(self, chunks: list[str], session_id: str = "msid-1") -> None:
        self._chunks = chunks
        self._session_id = session_id

    async def run_turn(self, **kwargs):  # noqa: ANN003, ANN201, ARG002
        yield {"type": "session_started", "session_id": self._session_id}
        for c in self._chunks:
            yield {"type": "text_delta", "text": c}


@pytest.mark.asyncio
async def test_build_mentor_session_ask_collects_text_and_captures_sid() -> None:
    ask = build_mentor_session_ask(
        provider="claude-code", model="", settings=object(),
        acting_as=ActingAs(mcp_config_path="/m.json"), project_path="/p",
        runner_builder=lambda **_kw: (_FakeRunner(["STE", "ER: x"], "msid-7"), None),
    )
    text, sid = await ask("", "supervise this")
    assert text == "STEER: x"
    assert sid == "msid-7"


@pytest.mark.asyncio
async def test_build_mentor_session_ask_runs_readonly() -> None:
    # The mentor session must be read-only (dev_mode=False) so it can never mutate.
    captured: dict[str, object] = {}

    def _capturing_builder(**kwargs: object) -> tuple[object, None]:
        captured.update(kwargs)
        return _FakeRunner(["ON-TRACK"]), None

    ask = build_mentor_session_ask(
        provider="claude-code", model="", settings=object(),
        acting_as=ActingAs(mcp_config_path="/m.json"), project_path="/p",
        runner_builder=_capturing_builder,
    )
    await ask("", "supervise this")
    assert captured["dev_mode"] is False


# --- mentor turn errors must propagate, not masquerade as empty notes -------- #


class _FakeErrorRunner:
    """run_turn yields optional text, then an error frame (e.g. a 401)."""

    def __init__(self, *, text_chunks: tuple[str, ...] = (), error: str = "401 auth") -> None:
        self._chunks = text_chunks
        self._error = error

    async def run_turn(self, **kwargs):  # noqa: ANN003, ANN201, ARG002
        yield {"type": "session_started", "session_id": "msid-err"}
        for c in self._chunks:
            yield {"type": "text_delta", "text": c}
        yield {"type": "error", "message": self._error, "code": "auth_error"}


@pytest.mark.asyncio
async def test_build_mentor_session_ask_raises_on_error_without_text() -> None:
    # A mentor turn that errors (401) with NO usable output must RAISE — otherwise
    # it returns "" → looks like "no notes" → worker runs on a raw, un-augmented
    # prompt behind the user's back (the bug this fixes).
    ask = build_mentor_session_ask(
        provider="claude-code", model="", settings=object(),
        acting_as=ActingAs(mcp_config_path="/m.json"), project_path="/p",
        runner_builder=lambda **_kw: (
            _FakeErrorRunner(error="401 Invalid authentication credentials"), None,
        ),
    )
    with pytest.raises(MentorTurnError, match="401"):
        await ask("", "supervise this")


@pytest.mark.asyncio
async def test_build_mentor_session_ask_returns_text_despite_transient_error() -> None:
    # A turn that DID produce usable text counts as success even if an error frame
    # also appeared — don't break a turn that recovered.
    ask = build_mentor_session_ask(
        provider="claude-code", model="", settings=object(),
        acting_as=ActingAs(mcp_config_path="/m.json"), project_path="/p",
        runner_builder=lambda **_kw: (
            _FakeErrorRunner(text_chunks=("NO", "NE"), error="transient blip"), None,
        ),
    )
    text, _sid = await ask("", "supervise this")
    assert text == "NONE"


def test_final_message_requires_the_projects_own_gate_to_be_green() -> None:
    """A weakened gate is not a gate.

    2026-07-27: the worker regressed `react-refresh/only-export-components` and
    reported lint `exit 0`, because the rule was `warn` and `pnpm lint` was a bare
    `eslint .` that ignores warnings. FINAL must not accept "lint passed" from a
    command that cannot fail, nor from linting a single file instead of the project.
    """
    m = _FINAL_MESSAGE
    assert "project's OWN quality gate" in m
    assert "GREEN" in m
    assert "weakened or narrowed" in m
    assert "reports success while emitting" in m


@pytest.mark.asyncio
async def test_final_review_states_a_red_quality_gate_with_its_output() -> None:
    """The worker's "lint passed" is not evidence; the agent-run exit code is.

    2026-07-27: a worker regressed a react-refresh rule and reported lint exit 0,
    because the rule was `warn` behind a command that ignored warnings. FINAL now
    judges an exit code the AGENT observed, plus the failing lines.
    """
    seen: list[str] = []

    async def _ask(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        seen.append(message)
        return "ON-TRACK", "sid"

    sup = MentorSupervisor(session=MentorSession(_ask))
    sup.observe_file_write("Edit", {"file_path": "x.tsx"})
    await sup.settle()
    sup.record_quality_gate(
        "pnpm lint", 1, "  73:17  warning  Fast refresh only works when...",
    )
    await sup.final_review()
    final = next(m for m in seen if "JOB: FINAL" in m)
    assert "`pnpm lint` was run by the agent (not the worker)" in final
    assert "RED (exit 1)" in final
    assert "Fast refresh only works" in final


@pytest.mark.asyncio
async def test_final_review_states_a_green_gate_without_output() -> None:
    seen: list[str] = []

    async def _ask(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        seen.append(message)
        return "ON-TRACK", "sid"

    sup = MentorSupervisor(session=MentorSession(_ask))
    sup.observe_file_write("Edit", {"file_path": "x.tsx"})
    await sup.settle()
    sup.record_quality_gate("pnpm lint", 0, "")
    await sup.final_review()
    final = next(m for m in seen if "JOB: FINAL" in m)
    assert "GREEN" in final
    assert "gate output (tail)" not in final


@pytest.mark.asyncio
async def test_final_review_says_so_when_no_gate_is_configured() -> None:
    """Silence would read as "the gate passed". It must read as "no evidence"."""
    seen: list[str] = []

    async def _ask(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        seen.append(message)
        return "ON-TRACK", "sid"

    sup = MentorSupervisor(session=MentorSession(_ask))
    sup.observe_file_write("Edit", {"file_path": "x.tsx"})
    await sup.settle()
    await sup.final_review()
    final = next(m for m in seen if "JOB: FINAL" in m)
    assert "NOT CONFIGURED" in final


@pytest.mark.asyncio
async def test_changed_code_tracks_writes_only() -> None:
    """The gate keys on this: a lint/test suite after pure Q&A costs minutes
    and proves nothing.

    Async because a sub-agent spawn now schedules a watch eval, which needs a
    running loop — the same property ``observe_file_write`` has always had.
    """
    sup = MentorSupervisor(session=_session())
    assert sup.changed_code is False
    sup.observe_reasoning("here is how auth works")
    sup.observe_tool_use("mcp__ai-council__brief_me_on")
    sup.observe_tool_use("Agent")
    assert sup.changed_code is False
    sup.observe_file_write("Write", {"file_path": "x.py"})
    assert sup.changed_code is True
    await sup.aclose()


def test_augment_message_names_the_binding_blind_spot() -> None:
    """Not "analyse deeper" — the contract already says that. What was missing is
    the specific fact that `brief_me_on <file>` cannot surface a rule bound to the
    files its cleanup already fixed, plus the second question that covers it."""
    m = _AUGMENT_MESSAGE
    assert "bindings record where the work was DONE" in m
    assert "files it FIXED" in m
    assert "a file of this KIND" in m
    assert "not_bound_here" in m


class TestCodeReview:
    """The one mentor job that reads the code.

    Every other job reads the worker's ACCOUNT of its work and asks process
    questions — real stack, no proxy, knowledge written, gate green. Measured
    2026-07-30: a slug helper shipped where a fully Russian title produced `''`
    while its button stayed enabled and inert, and `Добавить OAuth login` produced
    `feat/oauth-login` with the verb silently dropped. Seven ASCII-only unit tests,
    all green; every gate opened honestly. The defect was in what nobody asked.
    """

    async def test_findings_become_a_correction(self) -> None:
        from council_agent.mentor_supervisor import MentorSession, MentorSupervisor

        seen: list[str] = []

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            seen.append(message)
            return (
                "STEER: `Добавить OAuth login` → `feat/oauth-login` — the Cyrillic\n"
                "verb is dropped and the result still looks correct.",
                session_id or "s1",
            )

        sup = MentorSupervisor(session=MentorSession(_ask))
        await sup.review_changes("+ export function suggestBranchName(...)")
        # The reviewer was actually handed the code…
        assert "suggestBranchName" in seen[0]
        assert "JOB: REVIEW" in seen[0]
        # …and the finding reached the worker WITH its reproduction case, which is
        # the only part that makes it actionable.
        steer = sup.take_pending_steer()
        assert "Добавить OAuth login" in steer
        assert "verb is dropped" in steer

    async def test_a_sound_change_costs_nothing(self) -> None:
        """A reviewer that always finds something is one nobody believes."""
        from council_agent.mentor_supervisor import MentorSession, MentorSupervisor

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            return "NO FINDINGS", session_id or "s1"

        sup = MentorSupervisor(session=MentorSession(_ask))
        await sup.review_changes("+ a trivial, correct change")
        assert sup.take_pending_steer() == ""

    async def test_an_unparseable_reply_never_invents_a_defect(self) -> None:
        from council_agent.mentor_supervisor import MentorSession, MentorSupervisor

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            return "I think maybe there could be an issue somewhere?", session_id or "s1"

        sup = MentorSupervisor(session=MentorSession(_ask))
        await sup.review_changes("+ x")
        assert sup.take_pending_steer() == ""

    async def test_a_reviewer_outage_does_not_wedge_the_turn(self) -> None:
        from council_agent.mentor_supervisor import MentorSession, MentorSupervisor

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            raise RuntimeError("mentor is down")

        sup = MentorSupervisor(session=MentorSession(_ask))
        await sup.review_changes("+ x")  # must not raise
        assert sup.take_pending_steer() == ""

    async def test_nothing_to_review_is_not_a_review(self) -> None:
        """A turn that changed no code must not burn a mentor call, and must never
        be reported as reviewed."""
        from council_agent.mentor_supervisor import MentorSession, MentorSupervisor

        calls = 0

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            nonlocal calls
            calls += 1
            return "NO FINDINGS", session_id or "s1"

        sup = MentorSupervisor(session=MentorSession(_ask))
        await sup.review_changes("   ")
        assert calls == 0

    async def test_an_existing_correction_is_not_clobbered(self) -> None:
        """The per-write watch already spoke; that steer goes first and the review
        re-runs on the next loop iteration."""
        from council_agent.mentor_supervisor import MentorSession, MentorSupervisor

        calls = 0

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            nonlocal calls
            calls += 1
            return "STEER: something else", session_id or "s1"

        sup = MentorSupervisor(session=MentorSession(_ask))
        sup._pending_steer = "the watch got here first"  # noqa: SLF001
        await sup.review_changes("+ x")
        assert calls == 0
        assert sup.take_pending_steer() == "the watch got here first"


class TestReviewReplyParsing:
    """A review carries up to three findings, each with its reproduction case.

    `parse_watch` keeps only the first line — right for a one-instruction watch
    steer, and it would strip exactly the part that makes a finding actionable.
    """

    def test_keeps_the_lines_after_the_first(self) -> None:
        from council_agent.mentor_supervisor import parse_review

        got = parse_review(
            "STEER: two findings.\n"
            "1. `Привет` → `''` — button enabled, click does nothing.\n"
            "2. guard checks name.trim(), breaks on empty slug.",
        )
        assert "Привет" in got
        assert "guard checks" in got

    def test_no_findings_is_silence(self) -> None:
        from council_agent.mentor_supervisor import parse_review

        assert parse_review("NO FINDINGS") == ""

    def test_prose_is_silence(self) -> None:
        from council_agent.mentor_supervisor import parse_review

        assert parse_review("Looks fine to me overall.") == ""


class TestSupervisionIsObservable:
    """A journal you cannot check things by is not a journal.

    Asked "did the code review run on this task?" on 2026-07-30, the log could not
    answer. It carried the mentor's ENTIRE system prompt on every invocation —
    thousands of characters, repeated — while the JOB marker travels on stdin and
    reached no log line at all. Enormous and uninformative at the same time.

    Logging at `ask()` and deriving the job from the message means a job added
    later cannot forget to announce itself — the alternative is a per-caller
    parameter, i.e. a second list to keep in sync.
    """

    def test_every_job_is_recognised_from_its_own_marker(self) -> None:
        from council_agent.mentor_supervisor import (
            _AUGMENT_MESSAGE,
            _FINAL_MESSAGE,
            _REVIEW_MESSAGE,
            _TRIAGE_MESSAGE,
            _WATCH_MESSAGE,
            _job_of,
        )

        assert _job_of(_AUGMENT_MESSAGE.format(request="x")) == "AUGMENT"
        assert _job_of(_TRIAGE_MESSAGE.format(plan="x")) == "TRIAGE"
        assert _job_of(_WATCH_MESSAGE.format(trajectory="x")) == "WATCH"
        assert _job_of(_REVIEW_MESSAGE.format(diff="x")) == "REVIEW"
        assert _job_of(_FINAL_MESSAGE.format(trajectory="x")) == "FINAL"

    def test_an_unmarked_message_is_named_not_guessed(self) -> None:
        from council_agent.mentor_supervisor import _job_of

        assert _job_of("hello there") == "unknown"

    def test_the_verdict_is_one_word_not_the_essay(self) -> None:
        """A log line carrying three paragraphs of findings is a line nobody reads;
        the full text already reaches the worker and the chat."""
        from council_agent.mentor_supervisor import _verdict_of

        assert _verdict_of("NO FINDINGS") == "no-findings"
        assert _verdict_of("ON-TRACK") == "on-track"
        assert _verdict_of("STEER: do the thing\nand also this") == "steer"
        assert _verdict_of("APPROVE: fine") == "approve"
        assert _verdict_of("mumbling") == "other"

    def test_a_reply_its_own_parser_accepts_is_never_logged_off_grammar(self) -> None:
        """`verdict=other` is the ONLY signal in the log for "answered past the
        grammar" — the quantity AF-149 and AF-150 both say must be counted before
        anything is tightened. So it has to mean that, for every job.

        AUGMENT was the hole. Its marker is ``MUTATES:``, which `_verdict_of` did not
        know, so a PERFECTLY COMPLIANT augment reply logged `other` exactly like a
        prose one — and AUGMENT runs on every turn, so a count of `other` across jobs
        was dominated by replies that were correct. The instrument erred toward
        "the grammar is broken", the direction that reads as diligence and is not
        re-checked.

        The pairing is what carries the weight: the PARSER decides what the grammar
        is, and the log's one-word view of it may not disagree. Each row asserts both
        halves on the same string.
        """
        from council_agent.mentor_supervisor import (
            _verdict_of,
            parse_augment,
            parse_plan_triage,
            parse_review,
            parse_watch,
        )

        # (compliant reply, the parser that reads it, what accepting it looks like)
        assert parse_augment("MUTATES: yes\nnotes") == (True, "notes")
        assert _verdict_of("MUTATES: yes\nnotes") != "other"

        assert parse_watch("STEER: stop") == "stop"
        assert _verdict_of("STEER: stop") != "other"

        assert parse_watch("ON-TRACK") == ""
        assert _verdict_of("ON-TRACK") != "other"

        assert parse_review("STEER: a finding\nwith a case") != ""
        assert _verdict_of("STEER: a finding\nwith a case") != "other"

        assert parse_plan_triage("APPROVE: fine").action == "approve"
        assert _verdict_of("APPROVE: fine") != "other"

        # The control, and it is the half that makes the row above mean anything: the
        # SAME job answering past its grammar must still be `other`, or the signal
        # stops discriminating in the other direction.
        assert parse_augment("just some prose") == (False, "just some prose")
        assert _verdict_of("just some prose") == "other"

    async def test_a_job_is_logged_even_when_it_fails(self) -> None:
        """The failure case is the one the reader is trying to diagnose."""
        from council_agent.mentor_supervisor import _REVIEW_MESSAGE, MentorSession

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            raise RuntimeError("mentor is down")

        session = MentorSession(_ask)
        with pytest.raises(RuntimeError):
            await session.ask(_REVIEW_MESSAGE.format(diff="x"))


class TestTheJournalAnswersTheQuestionsPeopleAsk:
    """Designed from the scenarios, not from the one question I happened to be stuck on.

    The first version of this logging answered exactly "did the review run?" —
    because that was what I could not find out. Asked what ELSE anyone reaches for
    the journal for, it fell over on two counts, both real:

      * "which task was this?" — one agent serves many tasks and journald
        interleaves them, so an unattributed line can be read but not attributed,
        which is the same as missing when you are chasing one task.
      * "was there no review, or nothing to review?" — a job that ran and found
        nothing and a job that never ran both produced silence.

    Not covered, deliberately: the mentor's own cost/token spend (nowhere attributed
    yet) and journald retention (the durable record is chat_messages, which carries
    notes and approvals but not skips or failures).
    """

    async def test_every_line_carries_the_task_it_belongs_to(self) -> None:
        from council_agent.mentor_supervisor import _REVIEW_MESSAGE, MentorSession

        captured: list[dict] = []

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            return "NO FINDINGS", session_id or "s1"

        session = MentorSession(_ask, task_id="task-abc")
        with patch.object(
            mentor_supervisor.logger, "info",
            side_effect=lambda *a, **kw: captured.append(kw),
        ):
            await session.ask(_REVIEW_MESSAGE.format(diff="x"))
        assert captured and captured[0]["task_id"] == "task-abc"
        assert captured[0]["job"] == "REVIEW"

    async def test_a_skipped_review_says_so_and_says_why(self) -> None:
        """Silence is the ambiguity this logging exists to remove — a skip that logs
        nothing reads exactly like a review that found nothing."""
        from council_agent.mentor_supervisor import MentorSession, MentorSupervisor

        captured: list[dict] = []

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            raise AssertionError("must not be called")

        sup = MentorSupervisor(session=MentorSession(_ask, task_id="task-abc"))
        with patch.object(
            mentor_supervisor.logger, "info",
            side_effect=lambda *a, **kw: captured.append(kw),
        ):
            await sup.review_changes("   ")
        assert captured
        assert captured[-1]["job"] == "REVIEW"
        assert "no diff" in captured[-1]["reason"]

    async def test_a_review_deferred_to_a_pending_steer_is_distinguishable(self) -> None:
        from council_agent.mentor_supervisor import MentorSession, MentorSupervisor

        captured: list[dict] = []

        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            raise AssertionError("must not be called")

        sup = MentorSupervisor(session=MentorSession(_ask, task_id="task-abc"))
        sup._pending_steer = "the watch got here first"  # noqa: SLF001
        with patch.object(
            mentor_supervisor.logger, "info",
            side_effect=lambda *a, **kw: captured.append(kw),
        ):
            await sup.review_changes("+ real code")
        assert "already pending" in captured[-1]["reason"]


class TestTheReviewPromptTeachesShapeNotContent:
    """An example is the strongest instruction in a prompt.

    The first version taught the finding format with the very defect that motivated
    the feature — a Cyrillic slug losing its verb — and illustrated two of the five
    questions with the same case. The reviewer then "found" it. Generalisation and
    pattern-matching the example are indistinguishable from the outside, which made
    that run worthless as evidence.

    These assertions are a smoke alarm, not a proof: they cannot recognise a leak
    phrased differently. The tell in the wild is the same either way — a reviewer
    that keeps finding one kind of thing.
    """

    def test_the_prompt_carries_no_worked_example(self) -> None:
        from council_agent.mentor_supervisor import _REVIEW_MESSAGE

        body = _REVIEW_MESSAGE
        # A concrete arrow example is exactly how the contamination got in: the
        # format is taught as a FORM (`<input> -> <what happens>`), never filled in.
        assert "<input> -> <what actually" in body
        # Nothing from this product's own domain.
        for leaked in ("slug", "branch", "Cyrillic", "button", "field empty"):
            assert leaked.lower() not in body.lower(), (
                f"the review prompt names {leaked!r} — an illustration drawn from "
                "this codebase narrows the reviewer's search to its own shape"
            )

    def test_the_prompt_is_ascii_apart_from_typography(self) -> None:
        """A non-Latin character in the instructions is the loudest possible hint
        about which script to go looking at."""
        from council_agent.mentor_supervisor import _REVIEW_MESSAGE

        exotic = {c for c in _REVIEW_MESSAGE if ord(c) > 127} - {"—", "’"}
        assert not exotic, f"unexpected non-ASCII in the review prompt: {exotic}"

    def test_the_five_questions_are_all_still_asked(self) -> None:
        """Stripping the examples must not quietly strip a question with them."""
        from council_agent.mentor_supervisor import _REVIEW_MESSAGE

        for n in ("1.", "2.", "3.", "4.", "5."):
            assert f"\n{n} " in _REVIEW_MESSAGE


@pytest.mark.asyncio
class TestFinalReviewFailure:
    """The gate that judges the FINISHED turn must not vanish quietly.

    Observed 2026-08-01 (task 6422e11a): FINAL died with `403 Request not allowed`
    after 304s, on a mentor session that had already answered AUGMENT, nine
    WATCHes, a TRIAGE and a REVIEW — a blip, not a dead credential. The worker had
    ended its turn with the mandatory browser check undone; FINAL is what would
    have said so, and its silence read as approval.
    """

    @staticmethod
    def _sup(replies: list[object]) -> MentorSupervisor:
        """Supervisor whose session yields each reply in turn; an Exception
        instance is raised instead of returned."""
        remaining = list(replies)

        async def _ask(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
            item = remaining.pop(0)
            if isinstance(item, Exception):
                raise item
            return str(item), "sid-final"

        sup = MentorSupervisor(session=MentorSession(_ask))
        sup._trajectory = ["worker did things"]  # noqa: SLF001
        return sup

    async def test_a_transient_failure_is_retried(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import council_agent.mentor_supervisor as ms

        monkeypatch.setattr(ms, "_FINAL_RETRY_DELAY_S", 0.0)
        sup = self._sup([RuntimeError("403 Request not allowed"), "FINAL\nON-TRACK"])

        await sup.final_review()

        assert not sup.final_error, (
            "a single transient refusal lost the only review of the finished turn"
        )

    async def test_persistent_failure_is_remembered_not_swallowed(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import council_agent.mentor_supervisor as ms

        monkeypatch.setattr(ms, "_FINAL_RETRY_DELAY_S", 0.0)
        sup = self._sup([RuntimeError("403 Request not allowed")] * 3)

        await sup.final_review()

        assert "403" in sup.final_error, (
            "the handler cannot report a failed gate it was never told about, and "
            "silence there reads as approval"
        )

    async def test_the_worker_is_never_wedged_by_it(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Fail toward silence for the WORKER — it is already done. The reader is
        the one who must be told."""
        import council_agent.mentor_supervisor as ms

        monkeypatch.setattr(ms, "_FINAL_RETRY_DELAY_S", 0.0)
        sup = self._sup([RuntimeError("boom")] * 3)

        await sup.final_review()  # must not raise
        assert sup.pending_steer == ""

    async def test_a_successful_review_leaves_no_error(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Guards the guard: an always-set error would make every turn look
        unchecked."""
        import council_agent.mentor_supervisor as ms

        monkeypatch.setattr(ms, "_FINAL_RETRY_DELAY_S", 0.0)
        sup = self._sup(["FINAL\nON-TRACK"])

        await sup.final_review()

        assert sup.final_error == ""


# --- AF-150: a clean verdict and an unreadable one are different facts ------- #


@pytest.mark.parametrize(("job", "raw", "kind"), [
    # WATCH / FINAL — the grammar its own prompt asks for is STEER: / ON-TRACK.
    ("watch", "STEER: roll it back", mentor_supervisor.REPLY_STEER),
    ("watch", "ON-TRACK", mentor_supervisor.REPLY_CLEAN),
    ("watch", "on-track, nothing to add", mentor_supervisor.REPLY_CLEAN),
    ("watch", "The worker seems to be going the wrong way, it should stop",
     mentor_supervisor.REPLY_OFF_GRAMMAR),
    ("watch", "", mentor_supervisor.REPLY_OFF_GRAMMAR),
    # REVIEW asks for NO FINDINGS, not ON-TRACK — so the SAME reply classifies
    # differently per job. That is why the opener is a parameter and not a list.
    ("review", "NO FINDINGS", mentor_supervisor.REPLY_CLEAN),
    ("review", "STEER: x -> y: wrong", mentor_supervisor.REPLY_STEER),
    ("review", "ON-TRACK", mentor_supervisor.REPLY_OFF_GRAMMAR),
    ("review", "Looks fine to me overall", mentor_supervisor.REPLY_OFF_GRAMMAR),
])
def test_the_grammar_separates_a_clean_verdict_from_an_unreadable_reply(
    job: str, raw: str, kind: str,
) -> None:
    """The three shapes, per job, from the parser that defines each grammar.

    The discriminating half is the pair of OFF_GRAMMAR rows against their CLEAN
    neighbours: ``parse_watch`` / ``parse_review`` return exactly "" for both, so
    a caller reading the parser alone cannot tell "the mentor approved" from "the
    mentor said something we could not read". Before AF-150 that was the only
    signal there was, and the second case was counted as supervision.
    """
    classify = watch_reply_kind if job == "watch" else review_reply_kind
    parse = parse_watch if job == "watch" else parse_review
    assert classify(raw) == kind
    # The control: for CLEAN and OFF_GRAMMAR the old signal is identical, so this
    # test would prove nothing if it only asserted on the parser.
    if kind is not mentor_supervisor.REPLY_STEER:
        assert parse(raw) == ""


@pytest.mark.asyncio
async def test_an_unreadable_watch_reply_is_not_counted_as_supervision() -> None:
    """AF-150: an objection missing its ``STEER:`` prefix must not read as approval.

    ``watch_eval_count`` licenses exactly one sentence at the turn boundary —
    "Mentor watched this turn — no concerns." A reply whose meaning was never
    established cannot license it, and it is not a failed eval either: the mentor
    DID answer, so it gets its own bucket rather than vanishing.
    """
    off = MentorSupervisor(session=_session(
        watch="The worker seems to be going the wrong way, it should stop",
    ))
    off.observe_file_write("Edit", {"file_path": "x.py"})
    await off.settle()
    assert off.watch_eval_count == 0
    assert off.offgrammar_eval_count == 1
    assert off.pending_steer == ""

    # The control, same harness, one field different: a reply the grammar DOES
    # recognise still counts. Without this the assertions above would pass just as
    # well on a supervisor that had stopped counting anything at all.
    clean = MentorSupervisor(session=_session(watch="ON-TRACK"))
    clean.observe_file_write("Edit", {"file_path": "x.py"})
    await clean.settle()
    assert clean.watch_eval_count == 1
    assert clean.offgrammar_eval_count == 0
