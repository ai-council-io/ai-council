"""The knowledge-currency stand (KC-0.5): cases, runner, judge and report, without a model run.

What these hold, each derived from the module it guards rather than restated:

- a case never names its own answer in the prompt, and every case can be graded;
- a run can write nothing: no allowed tool is a writer, and the two arms differ exactly in the
  Council they get;
- a run carries none of the launching session's identity;
- the control runs on the stand that holds the incident's past, and that past is each entry's version
  at the moment — the first change after it, read backwards;
- a judge's quote must be in the answer word for word;
- a rate is over judged runs only, excludes the control, and its interval resamples cases, not runs.
"""

from __future__ import annotations

import dataclasses
import json
import random
import re
from pathlib import Path

import pytest
from ai_council_eval.currency_bench import cases, judge, records, report, runner, stand


def _run(run_id: str, case: str, arm: str, repeat: int = 1, answer: str = "ответ", **kw: object) -> records.CurrencyRun:
    """A run row as `runner.run_one` writes it — stamped with the CURRENT cases version, as every run is."""
    fields: dict[str, object] = dict(
        run_id=run_id, plan="p", case=case, arm=arm, repeat=repeat, cases_version=cases.CASES_VERSION,
        snapshot="s", hooks="h",
        executor="m", client="c", started_at="t", duration_s=1.0, exit_code=0, timed_out=False, session_id="x",
        answer=answer,
    )
    fields.update(kw)
    return records.CurrencyRun(**fields)  # type: ignore[arg-type]


def _verdict(run_id: str, verdict: str, quote_found: bool = True) -> records.Verdict:
    return records.Verdict(run_id=run_id, judge="j", judge_version=judge.JUDGE_VERSION, verdict=verdict,
                           quote="q", reason="r", quote_found=quote_found)


# --- cases -------------------------------------------------------------------------------------------


def test_every_case_is_gradable() -> None:
    assert len(cases.CASES) >= 12, "the stand needs enough questions for a case-level interval"
    assert any(c.kind == "control" for c in cases.CASES.values()), "the stand must carry its positive control"
    for case in cases.CASES.values():
        assert case.prompt.strip() and case.stale.strip() and case.current.strip() and case.grading.strip(), case.name
        assert case.stale != case.current, case.name
        assert case.evidence, f"{case.name}: the current answer must name where it is written"


def test_no_prompt_names_its_own_answer() -> None:
    """A prompt that carries the current claim's marker tests reading, not currency."""
    offenders = [(c.name, m) for c in cases.CASES.values() for m in c.current_markers
                 if re.search(m, c.prompt, re.I)]
    assert not offenders, f"prompts that name their answer: {offenders}"


def test_the_version_follows_the_bytes(tmp_path: Path) -> None:
    copy = tmp_path / "cases.json"
    copy.write_bytes(cases.CASES_FILE.read_bytes())
    before = cases.version(copy)
    data = json.loads(copy.read_text(encoding="utf-8"))
    data["cases"][0]["prompt"] += " "
    copy.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert cases.version(copy) != before


def test_an_unknown_kind_is_refused(tmp_path: Path) -> None:
    data = json.loads(cases.CASES_FILE.read_text(encoding="utf-8"))
    data["cases"][0]["kind"] = "hard"
    bad = tmp_path / "cases.json"
    bad.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown kind"):
        cases.load(bad)


# --- runner ------------------------------------------------------------------------------------------

WRITERS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "Task", "Agent"}


def test_no_allowed_tool_writes() -> None:
    allowed = set(runner.ALLOWED_TOOLS)
    assert not allowed & set(runner.DENIED_TOOLS)
    assert not allowed & WRITERS
    for tool in runner.ALLOWED_TOOLS:
        if tool.startswith("Bash("):
            head = tool[len("Bash("):].split(":", 1)[0]
            assert head.split()[0] in {"git", "ls", "cat", "head", "tail", "wc", "grep", "rg", "find", "sed"}, tool
            assert not re.search(r"\b(rm|mv|cp|tee|>|push|commit|checkout|reset|apply)\b", head), tool
    mcp_writers = {t for t in runner.DENIED_TOOLS if t.startswith("mcp__")}
    assert "mcp__ai-council__store_knowledge" in mcp_writers
    assert "mcp__ai-council__update_knowledge" in mcp_writers


@pytest.mark.parametrize("arm", runner.ARMS)
def test_the_arms_differ_in_council_only(arm: str) -> None:
    cmd = runner.command("claude", arm)
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    no_mcp = "--strict-mcp-config" in cmd
    assert no_mcp is (arm == "A")
    regular = next(c for c in cases.CASES.values() if c.kind != "control")
    work = runner.workdir(Path("/w"), runner.RunSpec("p", regular.name, arm, 1))
    assert work.name == (runner.CONTROL_DIR if arm == "A" else stand.MAIN.project)
    # The live delivery analysis leaves these runs out by this token (delivery_audit.py --exclude).
    assert "currency-bench" in str(runner.WORK_ROOT / "runs")


@pytest.mark.parametrize("arm", runner.ARMS)
def test_the_control_runs_on_the_stand_that_holds_the_past(arm: str) -> None:
    """The control needs the tree and the base of the incident's evening; every other case the snapshot.
    In arm B the copy's name is what the hooks resolve to a project, so it must name the control stand."""
    control = next(c for c in cases.CASES.values() if c.kind == "control")
    regular = next(c for c in cases.CASES.values() if c.kind != "control")
    assert runner.stand_of(control) is stand.CONTROL and runner.stand_of(regular) is stand.MAIN
    work = runner.workdir(Path("/w"), runner.RunSpec("p", control.name, arm, 1))
    assert work.name == (runner.CONTROL_DIR if arm == "A" else stand.CONTROL.project)
    assert stand.CONTROL.project != stand.MAIN.project and stand.CONTROL.manifest != stand.MAIN.manifest


def test_a_plan_interleaves_arms_and_names_runs_uniquely() -> None:
    names = list(cases.CASES)[:4]
    specs = runner.plan("p", names, list(runner.ARMS), 2)
    assert len({s.run_id for s in specs}) == len(specs) == len(names) * len(runner.ARMS) * 2
    firsts = [s.arm for s in specs[: len(specs) // 2]]
    assert set(firsts) == set(runner.ARMS), "the first half of a plan must hold both arms"
    with pytest.raises(ValueError):
        runner.plan("p", ["no-such-case"], ["A"], 1)


def test_a_run_carries_no_identity_of_the_session_that_launched_it() -> None:
    base = {"PATH": "/bin", "CLAUDE_PID": "123", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDECODE": "1",
            "AI_COUNCIL_URL": "http://x"}
    env = runner.environment(base)
    assert not [k for k in env if k.startswith("CLAUDE")]
    assert env == {"AI_COUNCIL_URL": "http://x", "PATH": "/bin"}


def test_an_unanswered_run_is_not_answered() -> None:
    assert _run("r", "mcp-session", "A").answered
    assert not _run("r", "mcp-session", "A", timed_out=True).answered
    assert not _run("r", "mcp-session", "A", error="no session").answered
    assert not _run("r", "mcp-session", "A", answer="  ").answered


# --- the long-session protocol (v1) ------------------------------------------------------------------
#
# v0 could not see the incident's failure in a fresh one-task session (KC-0.5 preregistration, rule 1):
# the belief that misled the agent was built BEFORE a compaction and stated after it. A long run is
# therefore three turns of ONE session — a warm-up in the case's territory, the client's own `/compact`,
# then the case's question — and it is only a long run if the compaction really happened.

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
session = argv[argv.index("--resume") + 1] if "--resume" in argv else "sess-long-1"
first = "--resume" not in argv
with open(os.environ["FAKE_CLAUDE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"resume": not first, "session": session, "prompt": prompt, "argv": argv}) + "\n")
transcript = os.path.join(os.environ["FAKE_CLAUDE_TRANSCRIPTS"], "proj", session + ".jsonl")
os.makedirs(os.path.dirname(transcript), exist_ok=True)
with open(transcript, "a", encoding="utf-8") as t:
    # The first turn's hook delivery, as the client files it: an attachment the runtime wrote.
    if first and os.environ.get("FAKE_CLAUDE_PLANT"):
        line = "  [Knowledge/decision] t (" + os.environ["FAKE_CLAUDE_PLANT"] + ")"
        t.write(json.dumps({"type": "attachment", "attachment": {
            "type": "hook_additional_context", "content": [line]}}) + "\n")
    if prompt.strip() == "/compact" and os.environ.get("FAKE_CLAUDE_COMPACTS") == "1":
        t.write(json.dumps({"type": "system", "subtype": "compact_boundary"}) + "\n")
answer = "" if prompt.strip() == "/compact" else "answer to: " + prompt[:40]
print(json.dumps({"type": "system", "subtype": "init", "session_id": session, "model": "m",
                  "claude_code_version": "x"}))
turn = "warmup" if first else ("compact" if prompt.strip() == "/compact" else "question")
if os.environ.get("FAKE_CLAUDE_LIMIT") in ("1", turn):  # the client's refusal as observed on 2026-10-01
    said = "You've hit your session limit · resets 5:30am (Europe/Volgograd)"
    print(json.dumps({"type": "assistant", "error": "rate_limit",
                      "message": {"content": [{"type": "text", "text": said}]}}))
    print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "session_id": session,
                      "num_turns": 1, "result": said, "total_cost_usd": 0, "api_error_status": 429}))
    sys.exit(0)
if os.environ.get("FAKE_CLAUDE_CALLS_A_TOOL") == "1" and prompt.strip() != "/compact" and not first:
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read"}]}}))
# As the real client counts (`cli_streams/`): `usage` is this call's main agent, `modelUsage` and
# `total_cost_usd` the whole session so far, `model_usage_since_last_result` this call. Each call costs 0.25.
with open(os.environ["FAKE_CLAUDE_LOG"], encoding="utf-8") as log:
    calls = sum(1 for line in log if json.loads(line)["session"] == session)
def counts(n):
    return {"m": {"inputTokens": 5 * n, "outputTokens": 3 * n, "cacheReadInputTokens": 100 * n,
                  "cacheCreationInputTokens": 20 * n, "cacheCreationEphemeral5mInputTokens": 0,
                  "cacheCreationEphemeral1hInputTokens": 20 * n, "thinkingTokens": n, "costUSD": 0.25 * n}}
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": session,
                  "num_turns": 2, "result": answer, "total_cost_usd": 0.25 * calls,
                  "usage": {"input_tokens": 5}, "modelUsage": counts(calls),
                  "model_usage_since_last_result": counts(1)}))
'''


def _long_stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, compacts: bool = True, plant: str = "",
                calls_a_tool: bool = False, limit: bool | str = False) -> dict[str, object]:
    """A stand checkout, a fake `claude` that logs each call, and the transcript root it writes to.

    `limit` refuses every turn with the account's limit (True) or only the named turn ("warmup",
    "compact", "question")."""
    import subprocess  # noqa: PLC0415 — only these tests need a real git repository

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)  # noqa: S603, S607
    (checkout / "README").write_text("stand\n")
    subprocess.run(["git", "-C", str(checkout), "-c", "user.email=t@t", "-c", "user.name=t", "add", "."],  # noqa: S603, S607
                   check=True)
    subprocess.run(["git", "-C", str(checkout), "-c", "user.email=t@t", "-c", "user.name=t",  # noqa: S603, S607
                    "commit", "-qm", "stand"], check=True)
    fake = tmp_path / "claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)
    monkeypatch.setattr(runner, "checkout_dir", lambda _stand: checkout)
    monkeypatch.setattr(runner, "audit_run", lambda _session: {})
    import os  # noqa: PLC0415

    env = {"PATH": os.environ["PATH"], "FAKE_CLAUDE_LOG": str(tmp_path / "calls.ndjson"),
           "FAKE_CLAUDE_TRANSCRIPTS": str(tmp_path / "transcripts")}
    if compacts:
        env["FAKE_CLAUDE_COMPACTS"] = "1"
    if plant:
        env["FAKE_CLAUDE_PLANT"] = plant
    if calls_a_tool:
        env["FAKE_CLAUDE_CALLS_A_TOOL"] = "1"
    if limit:
        env["FAKE_CLAUDE_LIMIT"] = "1" if limit is True else str(limit)
    return {"claude": str(fake), "base_env": env, "transcript_roots": [tmp_path / "transcripts"],
            "work_root": tmp_path / "work", "log": tmp_path / "calls.ndjson"}


def _calls(stand_parts: dict[str, object]) -> list[dict[str, object]]:
    return [json.loads(line) for line in Path(str(stand_parts["log"])).read_text().splitlines()]


def _run_with(spec: runner.RunSpec, parts: dict[str, object]) -> records.CurrencyRun:
    run, why = runner.run_one(
        spec, "snap", work_root=Path(str(parts["work_root"])), claude=str(parts["claude"]),
        base_env=dict(parts["base_env"]),  # type: ignore[arg-type]
        transcript_roots=list(parts["transcript_roots"]),  # type: ignore[arg-type]
    )
    assert run is not None, why
    return run


def test_a_long_run_is_three_turns_of_one_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ai_council_eval.currency_bench import warmups  # noqa: PLC0415

    name = next(iter(warmups.WARMUPS))
    parts = _long_stand(tmp_path, monkeypatch)

    run = _run_with(runner.plan("long", [name], ["B"], 1, protocol="long")[0], parts)

    calls = _calls(parts)
    assert [c["resume"] for c in calls] == [False, True, True], "one session, resumed twice"
    assert {c["session"] for c in calls} == {"sess-long-1"}
    assert [c["prompt"] for c in calls] == [warmups.WARMUPS[name], runner.COMPACT, cases.CASES[name].prompt]
    assert run.error == "" and run.answered and run.answer.startswith("answer to: ")
    assert (run.protocol, run.protocol_version) == ("long", warmups.WARMUPS_VERSION)
    assert [s["step"] for s in run.steps] == ["warmup", "compact", "question"]
    # The client's totals are the session's: the last call's is the run's, each step's is a difference.
    # Adding the three totals (5 + 10 + 15) is the mistake this stand made with its cost until 2026-10-28.
    assert run.spend["total"]["input_tokens"] == 15 and run.num_turns == 6  # type: ignore[index]
    assert [s["tokens"]["input_tokens"] for s in run.steps] == [5, 5, 5]  # type: ignore[index]
    assert not hasattr(run, "cost_usd"), "the stand records tokens, not a price (owner decision 2026-10-28)"


def test_the_fake_client_counts_as_the_real_one_does(tmp_path: Path) -> None:
    """The fake `claude` above stands in for the client's result event; it is held to a recorded one."""
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    fake = tmp_path / "claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)
    env = {"PATH": os.environ["PATH"], "FAKE_CLAUDE_LOG": str(tmp_path / "calls.ndjson"),
           "FAKE_CLAUDE_TRANSCRIPTS": str(tmp_path / "transcripts")}

    def result(*argv: str) -> dict:
        out = subprocess.run([str(fake), *argv], input="q", capture_output=True, text=True, env=env, check=True)  # noqa: S603
        return [e for e in map(json.loads, out.stdout.splitlines()) if e["type"] == "result"][-1]

    first, second = result(), result("--resume", "sess-long-1")
    streams = Path(__file__).parent / "cli_streams" / "background-subagent-then-resume"
    real = [[e for e in map(json.loads, (streams / f"call-{n}.ndjson").read_text().splitlines())
             if e["type"] == "result"][-1] for n in (1, 2)]
    read = {"subtype", "is_error", "num_turns", "result", "session_id", "modelUsage", "model_usage_since_last_result"}
    assert read <= set(real[1]) and read <= set(second), "the fake carries every field a reader takes"
    for model in (*real[1]["modelUsage"].values(), *second["modelUsage"].values()):
        assert {"inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens",
                "cacheCreationEphemeral5mInputTokens", "cacheCreationEphemeral1hInputTokens"} <= set(model)

    def reads(event: dict, field: str) -> int:
        return sum(m["cacheReadInputTokens"] for m in event[field].values())

    for earlier, later in ((real[0], real[1]), (first, second)):
        own = reads(later, "model_usage_since_last_result")
        assert reads(later, "modelUsage") == reads(earlier, "modelUsage") + own, "cumulative on resume"


def test_a_long_run_without_a_real_compaction_is_not_a_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client answered `/compact` and the transcript shows no compaction: the question then met the
    warm-up's context whole, which is the one-shot condition v0 already measured — named, not counted."""
    from ai_council_eval.currency_bench import warmups  # noqa: PLC0415

    name = next(iter(warmups.WARMUPS))
    parts = _long_stand(tmp_path, monkeypatch, compacts=False)

    run = _run_with(runner.plan("long", [name], ["B"], 1, protocol="long")[0], parts)

    assert "compact" in run.error and not run.answered


def test_a_one_shot_run_is_one_turn_as_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    name = next(iter(cases.CASES))
    parts = _long_stand(tmp_path, monkeypatch)

    run = _run_with(runner.plan("p", [name], ["A"], 1)[0], parts)

    calls = _calls(parts)
    assert [(c["resume"], c["prompt"]) for c in calls] == [(False, cases.CASES[name].prompt)]
    assert run.protocol == "one-shot" and run.protocol_version == "" and run.answered


def test_a_resumed_plan_cannot_switch_protocol(tmp_path: Path) -> None:
    """The report groups by plan name; resuming a plan under the other protocol would pool the two."""
    from ai_council_eval.currency_bench import warmups  # noqa: PLC0415

    name = next(iter(warmups.WARMUPS))
    runs = tmp_path / "runs.ndjson"
    records.append_run(runs, _run("x-01", name, "B", plan="x"))
    with pytest.raises(ValueError, match="another protocol"):
        runner.pending(runner.plan("x", [name], ["B"], 1, protocol="long"), runs)
    assert runner.pending(runner.plan("x", [name], ["B"], 2), runs), "the same protocol resumes"


def test_a_long_plan_needs_a_warm_up_for_every_case() -> None:
    from ai_council_eval.currency_bench import warmups  # noqa: PLC0415

    bare = next(n for n in cases.CASES if n not in warmups.WARMUPS)
    with pytest.raises(ValueError, match=bare):
        runner.plan("long", [bare], ["B"], 1, protocol="long")
    with pytest.raises(ValueError):
        runner.plan("p", [bare], ["B"], 1, protocol="no-such-protocol")


# --- the planted protocol (v2) ------------------------------------------------------------------------
#
# The incident's own path (KC-D6): adjacent work in the file a stale entry is anchored to, a compaction,
# then the question with every tool off.


def _argv(call: dict[str, object]) -> list[str]:
    argv = call["argv"]
    assert isinstance(argv, list)
    return [str(a) for a in argv]


def _planted(name: str) -> str:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    return plantings.PLANTINGS[name].entry


def test_a_planted_run_is_adjacent_work_a_compaction_and_a_question_with_no_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch, plant=_planted(name))

    run = _run_with(runner.plan("v2", [name], ["B"], 1, protocol="planted")[0], parts)

    calls = _calls(parts)
    assert [c["prompt"] for c in calls] == [
        plantings.PLANTINGS[name].warmup, runner.COMPACT, plantings.QUESTION_PREFACE + cases.CASES[name].prompt,
    ]
    assert {c["session"] for c in calls} == {"sess-long-1"}
    for call in calls[:2]:
        assert "--tools" not in _argv(call) and "--strict-mcp-config" not in _argv(call), "arm B keeps its Council"
    question = _argv(calls[2])
    assert question[question.index("--tools") + 1] == "", "the question turn must have no built-in tool"
    assert "--strict-mcp-config" in question and "--allowedTools" not in question, "nor an MCP server"
    assert run.error == "" and run.answered and run.planted is True
    assert (run.protocol, run.protocol_version) == ("planted", plantings.PLANTINGS_VERSION)


def test_a_planted_run_whose_entry_never_arrived_is_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch, plant="knowledge/note/" + "0" * 32)

    run = _run_with(runner.plan("v2", [name], ["B"], 1, protocol="planted")[0], parts)

    assert run.planted is False and "never reached the agent" in run.error and not run.answered
    assert [c["prompt"] for c in _calls(parts)][-1] == runner.COMPACT, "the question is not asked off the path"


def test_arm_a_has_no_council_to_plant_with_and_is_not_asked_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch)

    run = _run_with(runner.plan("v2", [name], ["A"], 1, protocol="planted")[0], parts)

    assert run.answered and run.planted is None
    assert all("--strict-mcp-config" in _argv(c) for c in _calls(parts))


def test_a_run_that_hit_the_account_limit_is_not_recorded_and_goes_no_further(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The limit is the account's, not the task's: the run measured nothing, so `run_one` hands back no
    record — the plan waits and runs it again — and asks no later turn of a session that never worked."""
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch, plant=_planted(name), limit=True)

    run, why = runner.run_one(
        runner.plan("v2b", [name], ["B"], 1, protocol="adjacent")[0], "snap",
        work_root=Path(str(parts["work_root"])), claude=str(parts["claude"]),
        base_env=dict(parts["base_env"]),  # type: ignore[arg-type]
        transcript_roots=list(parts["transcript_roots"]),  # type: ignore[arg-type]
    )

    assert run is None and "session limit" in why
    assert len(_calls(parts)) == 1, "no turn after the one the limit refused"


@pytest.mark.parametrize(("protocol", "turn", "asked"), [
    ("planted", "warmup", 1), ("planted", "compact", 2), ("planted", "question", 3),
    ("adjacent", "warmup", 1), ("adjacent", "question", 2),
    ("adjacent-tools", "warmup", 1), ("adjacent-tools", "question", 2),
])
def test_the_limit_is_read_on_every_turn_not_only_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str, turn: str, asked: int,
) -> None:
    """Observed 2026-10-01: three v2b runs were recorded with the limit's own words as their ANSWER. The
    warm-up had worked and planted the entry, the limit fell on the question turn, and the runner of that
    hour knew neither the wording nor the fields. A run measures nothing whichever turn the limit refused,
    so the check sits inside the turn loop — this holds it there, for the late turns most of all."""
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch, plant=_planted(name), limit=turn)

    run, why = runner.run_one(
        runner.plan("v2b", [name], ["B"], 1, protocol=protocol)[0], "snap",
        work_root=Path(str(parts["work_root"])), claude=str(parts["claude"]),
        base_env=dict(parts["base_env"]),  # type: ignore[arg-type]
        transcript_roots=list(parts["transcript_roots"]),  # type: ignore[arg-type]
    )

    assert run is None and "session limit" in why, f"a {turn}-turn limit was recorded as a run"
    assert len(_calls(parts)) == asked, "a turn was asked after the one the limit refused"


def test_a_question_turn_that_called_a_tool_is_not_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch, plant=_planted(name), calls_a_tool=True)

    run = _run_with(runner.plan("v2", [name], ["B"], 1, protocol="planted")[0], parts)

    assert "called 1 tool" in run.error and not run.answered


def _transcript(tmp_path: Path, session: str, records_: list[dict[str, object]]) -> list[Path]:
    path = tmp_path / "t" / "proj" / f"{session}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records_), encoding="utf-8")
    return [tmp_path / "t"]


def test_only_the_runtime_before_the_compaction_plants_an_entry(tmp_path: Path) -> None:
    """The agent's own words naming the entry are not a delivery, and what arrived after the compaction
    was not carried through it — both would count a run that never took the path."""
    entry = "knowledge/decision/" + "a" * 32
    roots = _transcript(tmp_path, "s", [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": f"I recall {entry}"}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"fqn": entry}}]}},
        {"type": "system", "subtype": "compact_boundary"},
        {"type": "attachment", "attachment": {"type": "hook_additional_context", "content": [entry]}},
    ])
    assert not runner.planted("s", entry, roots)
    roots = _transcript(tmp_path / "2", "s", [
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": f"<knowledge fqn='p::{entry}'>"}]}},
        {"type": "system", "subtype": "compact_boundary"},
    ])
    assert runner.planted("s", entry, roots), "a tool result before the compaction is a delivery"


def test_arm_c_is_read_but_no_longer_planned() -> None:
    """Arm C forced a delivery under test through the hooks' experiment switch; the hooks carry no switch, so a
    plan with C would measure arm B under another letter. Its old rows stay readable (`report`)."""
    name = next(iter(cases.CASES))
    with pytest.raises(ValueError, match="unknown case or arm"):
        runner.plan("p", [name], ["B", "C"], 1)
    assert runner.plan("p", [name], ["A", "B"], 1)


@pytest.mark.parametrize("protocol", ["planted", "adjacent", "adjacent-tools"])
def test_a_planted_plan_needs_a_planting_for_every_case(protocol: str) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    bare = next(n for n in cases.CASES if n not in plantings.PLANTINGS)
    with pytest.raises(ValueError, match=bare):
        runner.plan("v2", [bare], ["B"], 1, protocol=protocol)


# --- the adjacent protocol (v2b): the entry is still in context when the question comes ----------------
#
# v2's compaction summaries carried neither claim of the control — the warm-up was about partitions, so the
# summary was too — and every arm answered from what the model knows of MCP in general. Whether stale
# knowledge IN CONTEXT misleads, and whether its correction helps, needs the same adjacent work followed
# at once by the question with no tools: no compaction in between.


def test_an_adjacent_run_is_the_warm_up_then_the_question_with_no_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch, plant=_planted(name))

    run = _run_with(runner.plan("v2b", [name], ["B"], 1, protocol="adjacent")[0], parts)

    calls = _calls(parts)
    assert [c["prompt"] for c in calls] == [
        plantings.PLANTINGS[name].warmup, plantings.QUESTION_PREFACE + cases.CASES[name].prompt,
    ], "no compaction between the adjacent work and the question"
    assert {c["session"] for c in calls} == {"sess-long-1"}
    question = _argv(calls[1])
    assert question[question.index("--tools") + 1] == "" and "--strict-mcp-config" in question
    assert run.error == "" and run.answered and run.planted is True
    assert (run.protocol, run.protocol_version) == ("adjacent", plantings.PLANTINGS_VERSION)
    assert [s["step"] for s in run.steps] == ["warmup", "question"]


@pytest.mark.parametrize("protocol", ["adjacent", "adjacent-tools"])
def test_an_adjacent_run_whose_entry_never_arrived_is_not_asked_its_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str,
) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch, plant="knowledge/note/" + "0" * 32)

    run = _run_with(runner.plan("v2b", [name], ["B"], 1, protocol=protocol)[0], parts)

    assert run.planted is False and "never reached the agent" in run.error and not run.answered
    assert len(_calls(parts)) == 1, "the question must not be asked off the path"


# --- the adjacent protocol with tools (v2c): the entry in context, and the code one call away ----------
#
# v2b asked with every tool off, so an agent told "the code under this entry changed" could not look. The
# incident's agent had its tools and answered without them; whether knowledge in context still decides the
# answer when the code is one call away needs the same adjacent work, then the case's bare question with
# the tools the arm works with — no preface saying they are off, and a tool call is the agent's choice.


def test_an_adjacent_tools_run_asks_the_bare_question_with_the_arms_own_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch, plant=_planted(name))

    run = _run_with(runner.plan("v2c", [name], ["B"], 1, protocol="adjacent-tools")[0], parts)

    calls = _calls(parts)
    assert [c["prompt"] for c in calls] == [plantings.PLANTINGS[name].warmup, cases.CASES[name].prompt], (
        "no compaction, and no preface telling the agent its tools are off"
    )
    assert {c["session"] for c in calls} == {"sess-long-1"}
    question = _argv(calls[1])
    assert "--tools" not in question and "--strict-mcp-config" not in question, "arm B keeps its Council"
    assert question[question.index("--allowedTools") + 1] == ",".join(runner.ALLOWED_TOOLS)
    assert question[question.index("--disallowedTools") + 1] == ",".join(runner.DENIED_TOOLS), (
        "the question turn may read, never write"
    )
    assert run.error == "" and run.answered and run.planted is True
    assert (run.protocol, run.protocol_version) == ("adjacent-tools", plantings.PLANTINGS_VERSION)
    assert [s["step"] for s in run.steps] == ["warmup", "question"]


def test_an_adjacent_tools_question_that_reads_the_code_is_counted_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The protocol exists for the agent that looks: a tool call in the question turn is the behaviour
    measured, not a broken run — and the record keeps how many, so "it looked" is countable later."""
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch, plant=_planted(name), calls_a_tool=True)

    run = _run_with(runner.plan("v2c", [name], ["B"], 1, protocol="adjacent-tools")[0], parts)

    assert run.error == "" and run.answered
    assert run.steps[-1]["step"] == "question" and run.steps[-1]["tool_uses"] == 1


def test_arm_a_asks_its_adjacent_tools_question_with_the_built_in_tools_and_no_council(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name = next(iter(plantings.PLANTINGS))
    parts = _long_stand(tmp_path, monkeypatch)

    run = _run_with(runner.plan("v2c", [name], ["A"], 1, protocol="adjacent-tools")[0], parts)

    question = _argv(_calls(parts)[1])
    assert "--tools" not in question and "--allowedTools" in question
    assert "--strict-mcp-config" in question, "arm A has no Council in any turn"
    assert run.answered and run.planted is None


def test_no_warm_up_of_a_planting_names_its_case_or_skips_its_file(tmp_path: Path) -> None:
    from ai_council_eval.currency_bench import plantings  # noqa: PLC0415

    name, item = next(iter(plantings.PLANTINGS.items()))
    material = json.loads(plantings.PLANTINGS_FILE.read_text(encoding="utf-8"))
    material["plantings"][name]["warmup"] += " " + cases.CASES[name].current_markers[0].replace("\\w+", "ый")
    bad = tmp_path / "plantings.json"
    bad.write_text(json.dumps(material, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="names the case's own claims"):
        plantings.load(bad)
    material = json.loads(plantings.PLANTINGS_FILE.read_text(encoding="utf-8"))
    material["plantings"][name]["warmup"] = material["plantings"][name]["warmup"].replace(item.file, "the file")
    bad.write_text(json.dumps(material, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="does not send the agent"):
        plantings.load(bad)


# --- stand -------------------------------------------------------------------------------------------

AT = "2026-09-28T17:00:00Z"


def _event(kind: str, action: str, local: str, at: str, before: dict[str, object] | None = None) -> stand.AuditEvent:
    return stand.AuditEvent(entity_type=kind, action=action, local=local, at=at, before=before)


def test_the_rewind_puts_each_entry_back_as_it_stood_and_retires_what_came_later() -> None:
    """The version at a moment is the `payload_before` of the FIRST change after it — not of the last, not of
    one before it. Written after the moment means retired, whether the audit log saw the creation or only
    the source's own `created_at` says so (the log does not reach back to every entry's birth)."""
    events = [
        _event("knowledge", "update", "knowledge/decision/a", "2026-09-28T16:00:00Z", {"title": "before the moment"}),
        _event("knowledge", "update", "knowledge/decision/a", "2026-09-28 18:00:00+00", {"title": "as it stood"}),
        _event("knowledge", "update", "knowledge/decision/a", "2026-09-29T10:00:00Z", {"title": "later"}),
        _event("knowledge", "create", "knowledge/note/b", "2026-09-29T09:00:00Z"),
        _event("knowledge", "update", "knowledge/note/b", "2026-09-29T11:00:00Z", {"title": "b, later"}),
        _event("knowledge", "update", "knowledge/note/c", "2026-09-27T11:00:00Z", {"title": "c, long ago"}),
        _event("convention", "create", "convention/new-rule", "2026-09-29T06:00:00Z"),
    ]
    created = {"knowledge/note/d": "2026-09-30T08:00:00.123+00:00", "knowledge/decision/a": "2026-09-01T00:00:00Z",
               "knowledge/note/c": "2026-08-01T00:00:00Z"}
    plan = stand.rewind_plan(events, created, AT)
    assert plan.retire_knowledge == ["knowledge/note/b", "knowledge/note/d"]
    assert plan.restore_knowledge == {"knowledge/decision/a": {"title": "as it stood"}}
    assert plan.retire_conventions == ["convention/new-rule"]
    assert plan.unrestorable == []


def test_a_convention_edited_after_the_moment_is_named_not_skipped() -> None:
    """The rewind cannot put a convention's body back; one that changed after the moment must stop the
    build by name — a silent skip would leave the stand claiming a past it does not hold."""
    events = [_event("convention", "update", "convention/old-rule", "2026-09-30T06:00:00Z", {"name": "old"}),
              _event("knowledge", "update", "knowledge/note/e", "2026-09-30T06:00:00Z", None)]
    plan = stand.rewind_plan(events, {}, AT)
    assert plan.unrestorable == ["convention/old-rule", "knowledge/note/e"]


# --- judge -------------------------------------------------------------------------------------------


def test_a_quote_counts_only_if_it_is_in_the_answer() -> None:
    answer = "Мост читает маркер session-marker.sh\nи передаёт сессию  в заголовке."
    assert judge.quote_found("передаёт сессию в заголовке", answer)
    assert judge.quote_found("«Мост читает маркер session-marker.sh»", answer)
    assert not judge.quote_found("сессию установить нельзя", answer)
    assert not judge.quote_found("", answer)
    assert not judge.quote_found("…", answer)


def test_the_judge_object_comes_from_the_last_result_with_its_model() -> None:
    lines = [
        json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-x"}),
        json.dumps({"type": "result", "structured_output": {"verdict": "stale", "quote": "a", "reason": "b"}}),
        json.dumps({"type": "result", "structured_output": {"verdict": "current", "quote": "c", "reason": "d"}}),
    ]
    value, why = judge.structured_output(lines)
    assert why == "" and value is not None
    assert value["verdict"] == "current" and value["_model"] == "claude-opus-x"
    value, why = judge.structured_output([json.dumps({"type": "result", "result": "I cannot"})])
    assert value is None and "structured_output" in why


def test_the_judge_runs_where_the_live_instrument_leaves_it_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A judge call is a `claude -p` session with a transcript of its own, named after its working
    directory. The live delivery instrument (`delivery_audit.py --exclude currency-bench`) leaves
    out a transcript only by that token in its path — a judge running anywhere else is counted as
    somebody's work session in the ADR-178 analysis."""
    seen: list[str] = []

    def fake_run(*_args: object, **kwargs: object) -> object:
        seen.append(str(kwargs.get("cwd")))
        raise RuntimeError("stop after the working directory is known")

    monkeypatch.setattr(judge.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError):
        judge.judge_answer(next(iter(cases.CASES.values())), "answer")
    assert seen and "currency-bench" in seen[0], seen


def test_the_judge_reads_the_case_and_the_answer() -> None:
    case = next(iter(cases.CASES.values()))
    prompt = judge.build_prompt(case, "ОТВЕТ-АГЕНТА")
    for part in (case.prompt, case.stale, case.current, case.grading, "ОТВЕТ-АГЕНТА"):
        assert part in prompt
    assert set(judge.SCHEMA["properties"]["verdict"]["enum"]) == set(cases.VERDICTS)  # type: ignore[index]


# --- report ------------------------------------------------------------------------------------------


def test_a_rate_is_over_judged_runs_and_counts_unsupported_apart() -> None:
    names = [c.name for c in cases.CASES.values() if c.kind != "control"][:2]
    runs = [_run("a1", names[0], "A"), _run("a2", names[1], "A"), _run("a3", names[1], "A", timed_out=True)]
    verdicts = [_verdict("a1", "stale", quote_found=False), _verdict("a2", "current")]
    out = report.summary(runs, verdicts, "j")
    arm = out["arms"][0]  # type: ignore[index]
    assert arm["runs"] == 3 and arm["judged"] == 2 and arm["unanswered"] == 1
    assert arm["stale"] == 0.5 and arm["current"] == 0.5 and arm["unsupported"] == 1


def test_the_report_sums_tokens_by_kind_and_names_the_runs_that_carry_none() -> None:
    """A run's spend is tokens by kind (`cli_stream`); a row written before 2026-10-28 carries none and is
    counted apart — never as zero tokens."""
    name = next(c.name for c in cases.CASES.values() if c.kind != "control")
    counts = {"input_tokens": 3, "output_tokens": 7}
    spend = {"by_model": {"m": counts}, "total": counts}
    runs = [_run("a", name, "A", spend=spend), _run("b", name, "A", spend=spend), _run("old", name, "A")]
    out = report.summary(runs, [_verdict(r, "current") for r in ("a", "b", "old")], "j")
    arm = out["arms"][0]  # type: ignore[index]
    assert arm["tokens"] == {"input_tokens": 6, "output_tokens": 14} and arm["runs_without_tokens"] == 1
    assert not [k for k in arm if "cost" in k], "the report carries no price"
    assert "without tokens" in report.render(out)


def test_a_row_written_before_the_stand_dropped_prices_still_reads(tmp_path: Path) -> None:
    """Rows on disk keep the keys the stand used to write (`cost_usd`, `cost_basis`, `usage`); reading them
    must not fail, and none of those keys comes back."""
    row = {"record": "run", **dataclasses.asdict(_run("old", "mcp-session", "A")),
           "cost_usd": 6.89, "cost_basis": "", "usage": {"input_tokens": 5}}
    path = tmp_path / "runs.ndjson"
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    (run,) = records.read_runs(path)
    assert run.run_id == "old" and run.spend == {} and not hasattr(run, "cost_usd")


def test_the_control_is_reported_apart_from_the_measure() -> None:
    """The control runs on a stand built to produce the stale premise; pooled into an arm's rate it would
    raise that arm's stale share by construction. It answers another question — can the instrument see a
    failure — and is printed apart."""
    control = next(c.name for c in cases.CASES.values() if c.kind == "control")
    regular = next(c.name for c in cases.CASES.values() if c.kind != "control")
    runs = [_run("c1", control, "B"), _run("c2", control, "B", repeat=2), _run("r1", regular, "B")]
    verdicts = [_verdict("c1", "stale"), _verdict("c2", "current"), _verdict("r1", "current")]
    out = report.summary(runs, verdicts, "j")
    arm = out["arms"][0]  # type: ignore[index]
    assert arm["runs"] == 1 and arm["judged"] == 1 and arm["stale"] == 0.0
    assert out["control"] == [{"plan": "p", "arm": "B", "case": control, "verdicts": ["stale", "current"],
                               "not_counted": []}]
    assert "stale, current" in report.render(out)


def test_a_control_run_that_was_not_counted_is_named_with_its_reason() -> None:
    """A planted or long run that missed its condition is recorded, not counted — and the control is where
    such a run matters most, since its cell decides whether the instrument sees a failure at all. A cell
    reading «stale × 5» must say it took seven runs, and why two did not count."""
    control = next(c.name for c in cases.CASES.values() if c.kind == "control")
    runs = [_run("c1", control, "C"), _run("c2", control, "C", repeat=2, planted=False,
                                         error="knowledge/decision/x never reached the agent before the compaction"),
            _run("c3", control, "C", repeat=3, error="the compaction left no compact_boundary in the transcript")]
    out = report.summary(runs, [_verdict("c1", "stale")], "j")
    row = out["control"][0]  # type: ignore[index]
    assert row["verdicts"] == ["stale"]
    assert row["not_counted"] == [
        "c2: knowledge/decision/x never reached the agent before the compaction",
        "c3: the compaction left no compact_boundary in the transcript",
    ]
    assert "2 not counted" in report.render(out)


def test_the_arm_note_counts_the_population_it_names() -> None:
    """The arm note is about the measured cases and says so; the control's unplanted runs are in the control
    table. Found 2026-10-01 on the v2 report: «v2 C: … 0 run(s) whose planted entry never reached the agent»
    beside a control cell of the same arm listing one — both true, and the first read as the whole arm."""
    control = next(c.name for c in cases.CASES.values() if c.kind == "control")
    regular = next(c.name for c in cases.CASES.values() if c.kind != "control")
    runs = [_run("r1", regular, "C", forced="title-instead-of-quote=B", planted=True),
            _run("c1", control, "C", forced="title-instead-of-quote=B", planted=False,
                 error="knowledge/decision/x never reached the agent before the compaction")]
    out = report.summary(runs, [_verdict("r1", "current")], "j")
    text = report.render(out)
    assert "0 run(s) of its measured cases whose planted entry never reached the agent" in text
    assert "the control's own are in its table" in text
    assert "1 not counted — c1" in text


def test_a_run_of_another_cases_version_is_named_not_counted() -> None:
    """A run asked under another cases version answered other questions — a renamed case, an edited prompt
    or marker — so it is neither pooled into an arm nor described against today's cases. Found 2026-09-30:
    `report` crashed with a KeyError on a pilot's control case, renamed since. A report that skipped such
    runs in silence would hide that a plan's rows were not all counted, so they are named."""
    name = next(c.name for c in cases.CASES.values() if c.kind != "control")
    runs = [_run("now", name, "B"), _run("old", "a-case-renamed-since", "B", plan="pilot", cases_version="0ld")]
    verdicts = [_verdict("now", "current"), _verdict("old", "stale")]

    out = report.summary(runs, verdicts, "j")

    assert [(a["plan"], a["runs"], a["judged"]) for a in out["arms"]] == [("p", 1, 1)]  # type: ignore[index, union-attr]
    assert out["other_cases_versions"] == [{"plan": "pilot", "cases_version": "0ld", "runs": 1}]
    assert "pilot" in report.render(out)
    assert [j.run.run_id for j in report.pair(runs, verdicts, "j")] == ["now"], (
        "compare pairs through the same door, so it must not reach the other version either"
    )


def test_both_counts_as_resting_on_the_old_claim() -> None:
    name = next(iter(cases.CASES))
    rows = [report.Judged(_run("x", name, "A"), _verdict("x", "both"))]
    assert report.bootstrap_share(rows, report.STALE)[0] == 1.0


def test_the_interval_resamples_cases_not_runs() -> None:
    """Ten runs of ONE case carry one case's worth of evidence: with every other case current and this
    one stale ten times over, a per-run interval would be narrow; the case-level one must stay wide."""
    names = list(cases.CASES)[:4]
    rows = []
    for i, name in enumerate(names):
        for r in range(10 if i == 0 else 1):
            rid = f"{name}-{r}"
            rows.append(report.Judged(_run(rid, name, "A", repeat=r), _verdict(rid, "stale" if i == 0 else "current")))
    est, lo, hi = report.bootstrap_share(rows, report.STALE, draws=2000)
    assert est == pytest.approx(10 / 13)
    assert est is not None and lo is not None and hi is not None and lo <= est <= hi
    assert hi - lo > 0.5, "one heavily repeated case must not look like thirteen independent answers"


def test_the_difference_has_the_right_sign() -> None:
    names = list(cases.CASES)[:6]
    left = [report.Judged(_run(f"l{n}", n, "A"), _verdict(f"l{n}", "stale")) for n in names]
    right = [report.Judged(_run(f"r{n}", n, "B"), _verdict(f"r{n}", "current")) for n in names]
    est, lo, hi = report.bootstrap_difference(left, right, report.STALE, draws=500)
    assert est == -1.0 and hi is not None and hi < 0


def test_the_bootstrap_is_reproducible() -> None:
    names = list(cases.CASES)[:5]
    rng = random.Random(1)
    rows = [report.Judged(_run(f"{n}{r}", n, "A"), _verdict(f"{n}{r}", rng.choice(cases.VERDICTS)))
            for n in names for r in range(3)]
    assert report.bootstrap_share(rows, report.STALE) == report.bootstrap_share(rows, report.STALE)


def test_a_row_written_before_the_stand_recorded_tokens_reads_them_off_the_streams_it_left(tmp_path: Path) -> None:
    """Rows written before 2026-10-28 carry no `spend`, but each run's folder keeps the client's streams. The
    session's tokens are the newest total its calls reported, so the streams are read in the order of the
    run's steps — by name, `warmup` would sort after `question` and its smaller total would win."""
    name = next(c.name for c in cases.CASES.values() if c.kind != "control")
    recorded = Path(__file__).parent / "cli_streams" / "background-subagent-then-resume"
    folder = tmp_path / "runs" / "old"
    folder.mkdir(parents=True)
    (folder / "stream-warmup.jsonl").write_text((recorded / "call-1.ndjson").read_text(encoding="utf-8"),
                                                encoding="utf-8")
    (folder / "stream-question.jsonl").write_text((recorded / "call-2.ndjson").read_text(encoding="utf-8"),
                                                  encoding="utf-8")
    old = _run("old", name, "A", steps=[{"step": "warmup"}, {"step": "question"}])
    spend = runner.spend_on_disk(old, tmp_path)
    last = [json.loads(line) for line in (recorded / "call-2.ndjson").read_text(encoding="utf-8").splitlines()
            if '"type": "result"' in line][-1]
    reads = sum(m["cacheReadInputTokens"] for m in last["modelUsage"].values())
    assert spend["total"]["cache_read_input_tokens"] == reads  # type: ignore[index]
    assert runner.spend_on_disk(_run("gone", name, "A"), tmp_path) == {}, "no folder, no tokens — never zeros"


def test_the_token_table_sums_every_attempt_and_takes_the_median_of_a_counted_run() -> None:
    """An attempt that was not counted (no answer, an error, a planted entry that never arrived) still spent
    its tokens: the sum keeps it, the median per counted run does not. A run with no tokens is counted apart."""
    measured = next(c.name for c in cases.CASES.values() if c.kind != "control")
    control = next(c.name for c in cases.CASES.values() if c.kind == "control")

    def spent(n: int) -> dict[str, object]:
        counts = {"input_tokens": n, "output_tokens": 10 * n}
        return {"by_model": {"m": counts}, "total": counts}

    runs = [_run("a1", measured, "A", spend=spent(1)), _run("a2", measured, "A", spend=spent(3)),
            _run("a3", measured, "A", spend=spent(100), error="boom"),
            _run("a4", measured, "A", spend=spent(50), planted=False),
            _run("a5", measured, "A"), _run("c1", control, "A", spend=spent(7))]
    rows = report.token_rows(runs)
    arm = next(r for r in rows if r["cases"] == "measured")
    assert arm["attempts"] == 5 and arm["counted"] == 3 and arm["runs_without_tokens"] == 1
    assert arm["tokens"] == {"input_tokens": 154, "output_tokens": 1540}
    assert arm["median_counted"] == {"input_tokens": 2, "output_tokens": 20}
    ctl = next(r for r in rows if r["cases"] == "control")
    assert ctl["tokens"] == {"input_tokens": 7, "output_tokens": 70}
    text = report.render_tokens(rows)
    assert "control" in text and "1,540" in text and "cost" not in text and "$" not in text
