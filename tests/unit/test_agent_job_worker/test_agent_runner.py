"""Unit tests for the generic agent_runner core (ADR-055) — argv safety,
stream-json text collection, JSON-summary extraction, and the subprocess run."""
from __future__ import annotations

import inspect
import json
from typing import Any

import pytest
from agent_job_worker import agent_runner
from agent_job_worker.agent_runner import (
    _result_event_error,
    build_agent_argv,
    collect_assistant_text,
    find_summary,
    run_agent,
)
from ai_council_shared.agent_job_contract import ACCOUNT_LIMIT_ERROR_TYPE
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory


def _stream(text: str) -> str:
    return json.dumps(
        {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}},
    )


class TestArgv:
    def test_a_job_declares_its_tools_and_bypasses_nothing(self) -> None:
        """The allowlist is the surface, and no mode is passed to widen it.

        This test used to require `bypassPermissions` and was renamed rather than
        edited: it asserted the defect as the specification. Under that mode the
        allowlist next to it constrained nothing — measured 2026-09-09, both
        directions, in `test_the_allowlist_only_binds_under_a_checking_permission_mode`.
        """
        argv = build_agent_argv(
            claude_binary="claude", model="m", mcp_config_path="/mcp.json",
            allowed_tools="Read,mcp__ai-council__store_knowledge",
        )
        assert "bypassPermissions" not in argv
        assert "--strict-mcp-config" in argv
        i = argv.index("--allowedTools")
        assert "Bash" not in argv[i + 1]
        assert "Write" not in argv[i + 1]

    def test_oneshot_no_tools_omits_allowlist_and_mcp(self) -> None:
        """The no-tools generation posture: absent ``--allowedTools`` = no-tools
        surface, and ``--strict-mcp-config`` with no config = zero MCP servers.
        No ``bypassPermissions`` (nothing to bypass) and no ``--mcp-config``."""
        argv = build_agent_argv(claude_binary="claude", model="m")
        assert "--allowedTools" not in argv
        assert "--mcp-config" not in argv
        assert "bypassPermissions" not in argv
        assert "--strict-mcp-config" in argv
        # Still headless print mode with the chosen model.
        assert "-p" in argv
        assert argv[argv.index("--model") + 1] == "m"


class TestSummary:
    def test_collect_assistant_text_ignores_non_assistant(self) -> None:
        stdout = "\n".join([
            json.dumps({"type": "system", "message": {"content": []}}),
            _stream("hello"),
            "not json",
            json.dumps({"type": "result", "total_cost_usd": 0.1}),
        ])
        assert collect_assistant_text(stdout) == "hello"

    def test_find_summary_returns_array_under_key(self) -> None:
        stdout = _stream('done {"results": [{"file_id": "a", "status": "ingested"}]}')
        arr = find_summary(stdout, "results")
        assert arr == [{"file_id": "a", "status": "ingested"}]

    def test_find_summary_custom_key(self) -> None:
        # A different job can use its own summary key (e.g. ticketing).
        stdout = _stream('{"tickets": [{"ticket_id": "T-1", "status": "distilled"}]}')
        assert find_summary(stdout, "tickets") == [{"ticket_id": "T-1", "status": "distilled"}]

    def test_find_summary_absent_is_none(self) -> None:
        assert find_summary(_stream("no summary here"), "results") is None


class TestNoJobCanSkipValidation:
    """After ADR-072 this signature is the WHOLE guarantee, so it is gated.

    The product had two substrates for model work. The API-key one (`LLMClient` in rag-service)
    was removed because it was inert on every installation — which leaves this runner as the only
    door a model's output comes through, and `validate` as the only thing standing between a
    model's reply and the product acting on it.

    Derived from the signature rather than from a list of jobs: the author who adds job N+1 does
    not read this file, and a default on `validate` would let every future job skip the check
    without one test noticing. `correct` is checked the same way — "no corrections" must be a
    decision the job STATES (`correct=None`), not one it inherits by saying nothing.
    """

    def test_validate_and_correct_are_required_with_no_defaults(self) -> None:
        params = inspect.signature(run_agent).parameters

        for name in ("validate", "correct"):
            assert params[name].default is inspect.Parameter.empty, (
                f"`{name}` acquired a default. This runner is the only path a model's output "
                "takes into the product (ADR-072); a job that can omit this can act on a "
                "refusal or an unparseable answer without saying so."
            )

    def test_raw_stdout_has_no_public_door(self) -> None:
        """`_spawn_agent` is private so reaching unvalidated output has to be deliberate."""
        assert not hasattr(agent_runner, "spawn_agent")
        assert "run_agent" in agent_runner.__all__
        assert not any(name.endswith("spawn_agent") for name in agent_runner.__all__)


class TestSummaryExtractionSurvivesOrdinaryModelOutput:
    """One harmless extra character used to void a whole batch.

    Every host job (ingest, ticket distillation, the contradiction judge, branch naming)
    reads its answer through `find_summary`, and it matched the summary with

        \\{[^{}]*"<key>"\\s*:\\s*\\[.*?\\]\\s*\\}

    `[^{}]*` forbids ANY brace between the opening `{` and the key — so a sibling field with
    an object value, or a brace inside a string, made the summary unfindable. The job then
    reported "the run produced no usable JSON summary" and the entire batch was lost: not one
    bad row, all of them. Measured on the real function before the fix — cases 1-3 below all
    returned `None`.

    This is the defect AM-7.1's balanced, string-aware scanner was written for
    (`claude_bridge.llm_output`), on the substrate the product actually runs LLM work on.
    The cases are the ways a model varies its output while still obeying the instruction,
    not a list of shapes somebody imagined.
    """

    def test_a_sibling_field_with_an_object_value_does_not_hide_the_summary(self) -> None:
        stdout = _stream('{"meta": {"pairs": 3}, "verdicts": [{"pair_id": "p1"}]}')

        assert find_summary(stdout, "verdicts") == [{"pair_id": "p1"}]

    def test_a_brace_inside_a_string_does_not_hide_the_summary(self) -> None:
        stdout = _stream('{"note": "judged {3} pairs", "verdicts": [{"pair_id": "p1"}]}')

        assert find_summary(stdout, "verdicts") == [{"pair_id": "p1"}]

    def test_a_bracket_inside_a_reason_does_not_truncate_the_batch(self) -> None:
        """A judge citing an ADR is ordinary; it used to void every verdict in the batch."""
        stdout = _stream('{"verdicts": [{"pair_id": "p1", "reason": "see [ADR-071]} first"}]}')

        assert find_summary(stdout, "verdicts") == [
            {"pair_id": "p1", "reason": "see [ADR-071]} first"},
        ]

    def test_a_wrapped_summary_is_still_found(self) -> None:
        """The old matcher scanned any `{...}` span, so a wrapper did not hide the key."""
        stdout = _stream('{"result": {"verdicts": [{"pair_id": "p1"}]}}')

        assert find_summary(stdout, "verdicts") == [{"pair_id": "p1"}]

    def test_prose_with_stray_braces_before_the_summary_is_tolerated(self) -> None:
        stdout = _stream('I looked at {a} and {b}.\n{"verdicts": [{"pair_id": "p1"}]}')

        assert find_summary(stdout, "verdicts") == [{"pair_id": "p1"}]

    # --- Control cases: these MUST keep returning None -------------------------------

    def test_a_truncated_summary_is_refused_not_half_read(self) -> None:
        """A cut-off answer must not yield the rows that happened to arrive."""
        stdout = _stream('{"verdicts": [{"pair_id": "p1"}, {"pair_id": ')

        assert find_summary(stdout, "verdicts") is None

    def test_the_key_holding_something_other_than_a_list_is_refused(self) -> None:
        stdout = _stream('{"verdicts": "none found"}')

        assert find_summary(stdout, "verdicts") is None

    def test_another_jobs_key_is_not_answered(self) -> None:
        stdout = _stream('{"results": [{"file_id": "a"}]}')

        assert find_summary(stdout, "verdicts") is None

    def test_the_last_summary_wins(self) -> None:
        """A corrected second pass in the same transcript must override the first."""
        stdout = _stream(
            '{"verdicts": [{"pair_id": "old"}]} ... {"verdicts": [{"pair_id": "new"}]}',
        )

        assert find_summary(stdout, "verdicts") == [{"pair_id": "new"}]


class _FakeProc:
    def __init__(self, stdout: bytes, returncode: int = 0, stderr: bytes = b"") -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self, _stdin: bytes | None = None) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr

    def kill(self) -> None: ...
    async def wait(self) -> int:
        return self.returncode


def _accepts_anything(stdout: str) -> tuple[str, str | None]:
    return stdout, None


def _needs_summary(stdout: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    """The shape every batch job uses: the parser IS the validator."""
    arr = find_summary(stdout, "results")
    if arr is None:
        return None, "the run produced no usable JSON summary"
    return arr, None


class _Spy:
    """Feeds queued stdouts and records the argv each spawn was given."""

    def __init__(self, *stdouts: str) -> None:
        self._stdouts = list(stdouts)
        self.argvs: list[list[str]] = []
        self.prompts: list[str] = []

    async def __call__(self, *argv: Any, **kwargs: Any) -> _FakeProc:
        self.argvs.append([str(a) for a in argv])
        i = min(len(self.argvs) - 1, len(self._stdouts) - 1)
        return _FakeProc(self._stdouts[i].encode())


@pytest.mark.asyncio
class TestRunAgent:
    async def test_ok(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
            return _FakeProc(b'{"type":"assistant"}\n')

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", fake_exec)
        out = await run_agent(
            claude_binary="claude", model="m", mcp_config_path="/mcp.json",
            allowed_tools="Read", cwd="/tmp", prompt="p", timeout_seconds=5,
            validate=_accepts_anything, correct=None,
        )
        assert out.problem is None
        assert "assistant" in out.value
        assert out.attempts == 1

    async def test_spawn_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def boom(*_a: Any, **_k: Any) -> _FakeProc:
            raise OSError("no claude")

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", boom)
        out = await run_agent(
            claude_binary="claude", model="m", mcp_config_path="/mcp.json",
            allowed_tools="Read", cwd="/tmp", prompt="p", timeout_seconds=5,
            validate=_accepts_anything, correct=None,
        )
        assert out.problem is not None
        assert "spawn failed" in out.problem

    async def test_in_band_error_result_is_a_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The CLI exits 0 even when the MODEL call failed — it reports the
        error in-band as a ``result`` event with ``is_error``. That sentence
        is the cause the caller must surface, never parse as job output."""
        stdout = "\n".join([
            _stream("API Error: 400 event:error Model not exist."),
            json.dumps({
                "type": "result", "is_error": True, "api_error_status": 400,
                "result": "API Error: 400 event:error Model not exist.",
            }),
        ]) + "\n"

        async def fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
            return _FakeProc(stdout.encode())

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", fake_exec)
        out = await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p",
            timeout_seconds=5, validate=_accepts_anything, correct=None,
        )
        assert out.problem is not None
        assert "Model not exist" in out.problem

    async def test_a_cli_that_exits_before_the_model_speaks_is_named_by_its_stderr(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An argv the CLI refuses never reaches the model, and stderr is the only cause.

        Measured on claude 2.1.280 with an option it does not know: exit 1, stdout
        EMPTY, stderr `error: unknown option '--no-such-flag-xyz'`. That is what an
        older CLI answers to `--json-schema`. Read as a run with no output, it
        reached every job's validator as "the model returned no text" — a sentence
        about a model that never ran — and paid a correction that the CLI refused
        the same way.
        """
        async def fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
            return _FakeProc(
                b"", returncode=1, stderr=b"error: unknown option '--json-schema'\n",
            )

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", fake_exec)
        out = await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p",
            timeout_seconds=5, validate=_accepts_anything,
            correct=agent_runner.restate_summary("results"),
        )
        assert out.problem is not None
        assert "unknown option '--json-schema'" in out.problem
        assert "exited 1" in out.problem
        assert out.attempts == 1, "a CLI refusing its argv refuses the correction too"

    async def test_a_nonzero_exit_after_the_model_spoke_is_still_read(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control, and the case `AgentOutcome` keeps on purpose: a run that
        exits non-zero AFTER the model produced output is handed to the job's
        parser, which decides per item. Only a run the model never spoke in is a
        failure of the run itself."""
        async def fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
            return _FakeProc(
                (_stream('{"results": []}') + "\n").encode(),
                returncode=1, stderr=b"something the CLI said on the way out\n",
            )

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", fake_exec)
        out = await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p",
            timeout_seconds=5, validate=_needs_summary, correct=None,
        )
        assert out.problem is None
        assert out.value == []


#: The session limit as the client wrote it on 2026-10-01 (Claude Code 2.1.286), trimmed to the
#: events that decide; the same words reached 32 knowledge-review requests as failed attempts.
_LIMIT_SAID = "You've hit your session limit · resets 8:30pm (Europe/Volgograd)"
_LIMITED = "\n".join([
    json.dumps({"type": "system", "subtype": "init", "session_id": "s", "model": "m"}),
    json.dumps({"type": "assistant", "error": "rate_limit",
                "message": {"content": [{"type": "text", "text": _LIMIT_SAID}]}}),
    json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": _LIMIT_SAID,
                "num_turns": 1, "total_cost_usd": 0, "api_error_status": 429}),
]) + "\n"


@pytest.mark.asyncio
class TestAnAccountAtItsLimit:
    """A run that ended on the account's limit did not run the task (`claude_bridge.cli_limits`).

    Read as an answer it reached every job's validator as «no usable answer» and cost an attempt;
    corrected, it ended on the same limit. It is raised instead — typed and not retryable — so a
    caller that counts attempts can wait on it, and the run never pays a correction for it.
    """

    async def test_the_run_raises_the_typed_limit_and_pays_no_correction(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        spy = _Spy(_LIMITED)
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", spy)

        with pytest.raises(ApplicationError) as raised:
            await run_agent(
                claude_binary="claude", model="m", cwd="/tmp", prompt="p", timeout_seconds=60,
                validate=_needs_summary, correct=agent_runner.restate_summary("results"),
            )

        assert raised.value.type == ACCOUNT_LIMIT_ERROR_TYPE
        assert raised.value.non_retryable, "asking again before the limit lifts changes nothing"
        assert _LIMIT_SAID in str(raised.value)
        assert len(spy.argvs) == 1, "a correction would end on the same limit"

    async def test_the_limit_is_benign_and_says_when_it_lifts(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """2026-10-13: the weekly limit put a full traceback per job into the worker's log
        ("Completing activity as failed … ApplicationError: AgentAccountLimit"), and every request
        it stopped came back every fifteen minutes until the limit lifted hours later. BENIGN
        drops the traceback; the client's `resetsAt` tells the waiting caller when to come back."""
        resets = 1_792_494_000
        stdout = json.dumps({"type": "rate_limit_event", "rate_limit_info": {
            "status": "rejected", "resetsAt": resets, "rateLimitType": "seven_day",
        }}) + "\n" + _LIMITED
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", _Spy(stdout))

        with pytest.raises(ApplicationError) as raised:
            await run_agent(
                claude_binary="claude", model="m", cwd="/tmp", prompt="p", timeout_seconds=60,
                validate=_needs_summary, correct=None,
            )

        assert raised.value.category == ApplicationErrorCategory.BENIGN
        assert raised.value.details == ("2026-10-20T11:00:00+00:00",)
        assert "2026-10-20T11:00:00+00:00" in str(raised.value)

    async def test_a_limit_that_names_no_reset_says_so_with_an_empty_detail(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", _Spy(_LIMITED))

        with pytest.raises(ApplicationError) as raised:
            await run_agent(
                claude_binary="claude", model="m", cwd="/tmp", prompt="p", timeout_seconds=60,
                validate=_needs_summary, correct=None,
            )

        assert raised.value.category == ApplicationErrorCategory.BENIGN
        assert raised.value.details == ("",)

    async def test_a_retried_overload_that_then_answered_is_an_answer(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control the other way: an error on the way is not where the run ENDED."""
        stdout = "\n".join([
            json.dumps({"type": "assistant", "error": "overloaded",
                        "message": {"content": [{"type": "text", "text": "API Error: overloaded"}]}}),
            _stream('{"results": []}'),
            json.dumps({"type": "result", "is_error": False, "result": '{"results": []}'}),
        ]) + "\n"
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", _Spy(stdout))

        out = await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p", timeout_seconds=60,
            validate=_needs_summary, correct=None,
        )

        assert (out.value, out.problem) == ([], None)

    async def test_a_task_error_stays_the_job_s_failed_attempt(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An error result about the TASK is the job's to judge, as it always was."""
        stdout = json.dumps({"type": "result", "is_error": True,
                             "result": "Tool permission denied: Edit"}) + "\n"
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", _Spy(stdout))

        out = await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p", timeout_seconds=60,
            validate=_needs_summary, correct=None,
        )

        assert out.problem is not None
        assert "Tool permission denied" in out.problem


class _StdinRecorder:
    """Feeds queued stdouts and records what each spawn was given on stdin — the prompt."""

    def __init__(self, *stdouts: str) -> None:
        self._stdouts = list(stdouts)
        self.prompts: list[str] = []

    async def __call__(self, *_argv: Any, **_kwargs: Any) -> _FakeProc:
        stdout = self._stdouts[min(len(self.prompts), len(self._stdouts) - 1)]
        recorder = self

        class _Proc(_FakeProc):
            async def communicate(self, stdin: bytes | None = None) -> tuple[bytes, bytes]:
                recorder.prompts.append((stdin or b"").decode())
                return await super().communicate(stdin)

        return _Proc(stdout.encode())


def _schema_run(prose: str, answer: Any) -> str:  # noqa: ANN401 — whatever the schema held
    """A run under --json-schema: prose in the text, the answer in the result event."""
    return "\n".join([
        _stream(prose),
        json.dumps({"type": "result", "subtype": "success", "is_error": False,
                    "result": json.dumps(answer), "structured_output": answer}),
    ]) + "\n"


def _needs_findings_array(stdout: str) -> tuple[Any, str | None]:
    answer = agent_runner.schema_answer(stdout, array_key="findings")
    return (None, answer.problem) if answer.problem else (answer.value, None)


#: A refusal in the shape the CLI's model actually declines with — the same sentence the
#: activity-level tests feed through a real subprocess.
_DECLINE = "I'm sorry, but I can't help with reviewing this change."


class TestTheSchemaAnswerIsJudgedWhereItIsRead:
    """Under ``--json-schema`` a declining model still has to emit a schema-valid object, and
    the only one it can emit is the EMPTY one — the shape of "checked, nothing wrong". So the
    refusal is in the words, and the judgement of those words belongs to the one reader that
    turns the stream into the answer. It used to live in each validator: two jobs remembered
    it, and the third job to pass a schema would have been handed the empty object with nothing
    anywhere saying the model had declined (found by the live review of the change that added
    the schema, 2026-09-23)."""

    def test_a_refusal_carrying_an_empty_object_is_named_by_the_reader(self) -> None:
        answer = agent_runner.schema_answer(
            _schema_run(_DECLINE, {"findings": []}), array_key="findings",
        )

        assert answer.refused
        assert "refused" in answer.problem
        assert answer.words == _DECLINE, "the words are what the correction and the record show"

    def test_refusal_words_beside_findings_are_an_answer(self) -> None:
        """The findings are work the model did; their quotes are placed against the diff
        before anything trusts them. Declining-sounding prose next to them is not a refusal."""
        found = {"findings": [{"path": "a.py", "quote": "x = 1"}]}

        answer = agent_runner.schema_answer(_schema_run(_DECLINE, found), array_key="findings")

        assert not answer.refused
        assert answer.problem == ""
        assert answer.value == found

    def test_an_empty_object_without_refusal_words_is_the_clean_result(self) -> None:
        """The control for the first test: an empty array is the ordinary answer of a clean
        change, and calling it a problem would spend a correction asking the model to find
        something — which is how a review starts inventing."""
        answer = agent_runner.schema_answer(
            _schema_run("Reviewed both files; nothing breaks a rule.", {"findings": []}),
            array_key="findings",
        )

        assert not answer.refused
        assert answer.problem == ""
        assert answer.value == {"findings": []}

    def test_a_run_without_an_object_is_named(self) -> None:
        answer = agent_runner.schema_answer(_stream("prose only") + "\n", array_key="refuted")

        assert answer.value is None
        assert 'no structured object with a "refuted" array' in answer.problem
        assert "no text either" not in answer.problem, "it did return text"

    def test_a_silent_run_says_it_returned_no_text_either(self) -> None:
        answer = agent_runner.schema_answer("", array_key="findings")

        assert answer.problem.endswith("and it returned no text either")

    def test_an_object_without_the_array_is_named(self) -> None:
        answer = agent_runner.schema_answer(
            _schema_run("ok", {"findings": "none of note"}), array_key="findings",
        )

        assert not answer.refused
        assert 'carries no "findings" array' in answer.problem

    def test_the_unjudged_reader_is_not_part_of_the_runner_api(self) -> None:
        """A job cannot reach the raw object by its public name, so the only public way to
        read a schema answer is the judged one; the private reader is an intake the
        model-output boundary gate enumerates."""
        assert "structured_output" not in agent_runner.__all__
        assert not hasattr(agent_runner, "structured_output")
        assert "schema_answer" in agent_runner.__all__


@pytest.mark.asyncio
class TestEveryRunSaysWhatItSpent:
    """A group's budget is chosen by measurement (block 3), and the measurement is the CLI's own:
    the final `result` event carries the run's duration, its turn count and its tokens by model.
    Logged for every run of every job, so the number a budget is set from exists without a probe.
    No price (owner decision 2026-10-28)."""

    async def test_the_result_events_own_numbers_are_logged(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        stdout = "\n".join([
            _stream("done"),
            json.dumps({"type": "result", "subtype": "success", "is_error": False,
                        "result": "done", "duration_ms": 212_400, "num_turns": 7,
                        "total_cost_usd": 0.8123,
                        "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 12, "outputTokens": 3456,
                                                             "cacheReadInputTokens": 98_765,
                                                             "cacheCreationInputTokens": 4321}}}),
        ]) + "\n"

        async def fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
            return _FakeProc(stdout.encode())

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", fake_exec)
        with caplog.at_level("INFO", logger="agent_job_worker.agent_runner"):
            await run_agent(claude_binary="claude", model="m", cwd="/tmp", prompt="p",
                            timeout_seconds=5, validate=_accepts_anything, correct=None)

        said = " ".join(r.getMessage() for r in caplog.records)
        assert "212.4 s" in said, said
        assert "7 turn" in said, said
        assert "claude-sonnet-5-5: in 12, out 3,456, cache read 98,765, cache write 4,321" in said, said
        assert "$" not in said, "the client's list-price estimate is not logged"

    async def test_parallel_runs_are_told_apart_by_what_they_were_for(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Seven review calls ran at once on 2026-09-23, and a cost line that does not say which
        call it closes could not be tied to the units it measured — that took Temporal's history.
        The label rides the line, AFTER the numbers, so `grep "claude took"` still finds it."""
        stdout = "\n".join([
            _stream("done"),
            json.dumps({"type": "result", "subtype": "success", "is_error": False,
                        "result": "done", "duration_ms": 132_500, "num_turns": 13,
                        "total_cost_usd": 1.6805}),
        ]) + "\n"

        async def fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
            return _FakeProc(stdout.encode())

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", fake_exec)
        with caplog.at_level("INFO", logger="agent_job_worker.agent_runner"):
            await run_agent(claude_binary="claude", model="m", cwd="/tmp", prompt="p",
                            timeout_seconds=5, validate=_accepts_anything, correct=None,
                            label="2 unit(s) under 'svc'")

        lines = [r.getMessage() for r in caplog.records if "claude took" in r.getMessage()]
        assert len(lines) == 1, lines
        assert "132.5 s" in lines[0] and "2 unit(s) under 'svc'" in lines[0], lines[0]

    async def test_a_run_without_a_result_event_says_so_rather_than_zero(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """No result event is "not measured", never "0 s, 0 turns, 0 tokens" — a zero there would
        read as the cheapest run ever made."""
        async def fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
            return _FakeProc((_stream("partial") + "\n").encode())

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", fake_exec)
        with caplog.at_level("INFO", logger="agent_job_worker.agent_runner"):
            await run_agent(claude_binary="claude", model="m", cwd="/tmp", prompt="p",
                            timeout_seconds=5, validate=_accepts_anything, correct=None)

        said = " ".join(r.getMessage() for r in caplog.records)
        assert "no result event" in said, said
        assert "0.0 s" not in said and "tokens unknown" not in said, said


@pytest.mark.asyncio
class TestACorrectionUnderASchema:
    async def test_the_rejected_object_is_what_the_correction_shows(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Under --json-schema the answer is the object, not the text around it — so a
        correction that showed only the text would ask the model to fix something it
        cannot see. Found by the live reviewer of this change, 2026-09-23."""
        spawns = _StdinRecorder(
            _schema_run("Here is my review.", {"findings": "none of note"}),
            _schema_run("Corrected.", {"findings": []}),
        )
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", spawns)

        out = await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p",
            timeout_seconds=300, validate=_needs_findings_array,
            correct=agent_runner.REGENERATE, json_schema='{"type": "object"}',
        )

        assert out.value == {"findings": []}
        assert len(spawns.prompts) == 2
        correction = spawns.prompts[1]
        assert '{"findings": "none of note"}' in correction, (
            "the correction never showed the model the object that was rejected"
        )
        assert "Here is my review." in correction, "the words it wrote are still shown"

    async def test_a_run_without_an_object_shows_its_words_alone(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control: nothing is invented when there was no object to show."""
        spawns = _StdinRecorder(_stream("only prose") + "\n", _schema_run("ok", {"findings": []}))
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", spawns)

        await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p",
            timeout_seconds=300, validate=_needs_findings_array,
            correct=agent_runner.REGENERATE, json_schema='{"type": "object"}',
        )

        assert "only prose" in spawns.prompts[1]
        assert "structured object:" not in spawns.prompts[1]

    async def test_a_text_only_correction_cannot_ride_a_schema(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`restate_summary` asks for the summary as TEXT, and a job with a schema reads the
        OBJECT: paired, the correction would ask for an answer the validator never looks at,
        silently in both directions. Refused at the call, before anything is spawned — a
        guard rather than a paragraph (the live review of this change, 2026-09-23)."""

        async def _must_not_spawn(*_argv: Any, **_kwargs: Any) -> _FakeProc:
            raise AssertionError("a refused combination must not start a run")

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", _must_not_spawn)

        with pytest.raises(ValueError, match="json_schema") as refusal:
            await run_agent(
                claude_binary="claude", model="m", cwd="/tmp", prompt="p",
                timeout_seconds=300, validate=_needs_findings_array,
                correct=agent_runner.restate_summary("results"),
                json_schema='{"type": "object"}',
            )

        assert "REGENERATE" in str(refusal.value), "the refusal names the policy that fits"


@pytest.mark.asyncio
class TestTheValidationSeam:
    """Validation lives HERE so no job can forget it.

    `validate` is a required keyword argument and `run_agent` returns the PARSED value, so a new
    job cannot typecheck without deciding what a usable answer looks like. That is the registry
    convention's option 1 — the guarantee travels with the code that creates the instance —
    rather than a list of jobs somebody has to remember to extend.
    """

    async def test_a_garbled_summary_is_corrected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = _Spy(
            _stream("I did the work but forgot the summary"),
            _stream('{"results": [{"file_id": "a", "status": "ingested"}]}'),
        )
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", spy)
        out = await run_agent(
            claude_binary="claude", model="m", mcp_config_path="/mcp.json",
            allowed_tools="Read,mcp__ai-council__store_knowledge", cwd="/tmp",
            prompt="p", timeout_seconds=300,
            validate=_needs_summary, correct=agent_runner.restate_summary("results"),
        )
        assert out.problem is None
        assert out.value == [{"file_id": "a", "status": "ingested"}]
        assert out.corrected is True
        assert out.attempts == 2

    async def test_the_restatement_carries_no_tools(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The load-bearing property of the whole batch-job design.

        These agents hold knowledge-WRITE tools. A correction that kept them could store the
        same entries a second time, so the correction must be a pure restatement of the summary
        over the first pass's own transcript — no tools, no MCP servers, nothing to duplicate.
        """
        spy = _Spy(
            _stream("work done, summary malformed"),
            _stream('{"results": []}'),
        )
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", spy)
        await run_agent(
            claude_binary="claude", model="m", mcp_config_path="/mcp.json",
            allowed_tools="Read,mcp__ai-council__store_knowledge", cwd="/tmp",
            prompt="p", timeout_seconds=300,
            validate=_needs_summary, correct=agent_runner.restate_summary("results"),
        )
        assert len(spy.argvs) == 2, "the correction never ran"
        first, second = spy.argvs
        assert "--allowedTools" in first and "store_knowledge" in " ".join(first)
        assert "--allowedTools" not in second, "the retry could write knowledge twice"
        assert "--mcp-config" not in second
        assert "bypassPermissions" not in second

    async def test_a_job_that_never_corrects_says_why(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        spy = _Spy(_stream("no summary at all"))
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", spy)
        out = await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p",
            timeout_seconds=300, validate=_needs_summary, correct=None,
        )
        assert len(spy.argvs) == 1
        assert out.corrected is False
        assert out.skipped, "an unexplained absence reads as a retry that failed"

    async def test_an_exhausted_budget_declines_the_correction(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No deadline is ever exceeded to buy a correction.

        `timeout_seconds` is the budget for the WHOLE call. A first pass that spent it leaves
        nothing, and the honest outcome is a named skip — not a retry that gets killed halfway,
        and not a silent `corrected=False` that looks like a correction which failed.
        """
        spy = _Spy(_stream("no summary"))
        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", spy)
        clock = iter([0.0, 295.0, 299.0, 299.0, 299.0])
        monkeypatch.setattr(agent_runner, "_now", lambda: next(clock))
        out = await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p",
            timeout_seconds=300, validate=_needs_summary,
            correct=agent_runner.restate_summary("results"),
        )
        assert len(spy.argvs) == 1, "a correction started with no budget left"
        assert out.attempts == 1
        assert out.corrected is False
        assert "budget" in out.skipped.lower()
        assert out.problem is not None, "the original fault must survive the skip"


class TestRestatementPrompt:
    def test_every_correction_policy_states_whether_it_reads_the_object(self) -> None:
        """The field has no default, so a new policy cannot be built without answering
        whether its retry can see the object a schema job is judged on."""
        assert agent_runner.REGENERATE.schema_aware is True
        assert agent_runner.restate_summary("results").schema_aware is False
        with pytest.raises(TypeError):
            agent_runner.CorrectionPolicy(  # type: ignore[call-arg]
                prompt_for=lambda *_: "", keep_tools=False,
            )

    def test_it_forbids_redoing_the_work(self) -> None:
        """Repeating the work is exactly what this correction exists to avoid."""
        policy = agent_runner.restate_summary("results")
        prompt = policy.prompt_for("original", _stream("I stored 3 entries"), "no summary")
        assert "not repeat" in prompt.lower() or "already" in prompt.lower()

    def test_it_shows_the_transcript_and_the_problem(self) -> None:
        policy = agent_runner.restate_summary("results")
        prompt = policy.prompt_for("original", _stream("I stored 3 entries"), "no summary")
        assert "I stored 3 entries" in prompt
        assert "no summary" in prompt
        assert '"results"' in prompt

    def test_it_sends_assistant_text_not_the_raw_transcript(self) -> None:
        """A stream-json stdout is mostly protocol noise; sending it wastes the budget."""
        policy = agent_runner.restate_summary("results")
        prompt = policy.prompt_for("original", _stream("the answer"), "no summary")
        assert '"type": "assistant"' not in prompt


class TestResultEventError:
    def test_error_result_returns_its_sentence(self) -> None:
        stdout = json.dumps({
            "type": "result", "is_error": True,
            "result": "API Error: 400 Model not exist.",
        })
        assert _result_event_error(stdout) == "API Error: 400 Model not exist."

    def test_clean_result_returns_empty(self) -> None:
        stdout = json.dumps({"type": "result", "is_error": False, "result": "done"})
        assert _result_event_error(stdout) == ""

    def test_no_result_event_returns_empty(self) -> None:
        assert _result_event_error(_stream("hello")) == ""

    def test_error_without_text_falls_back_to_status(self) -> None:
        stdout = json.dumps({"type": "result", "is_error": True, "api_error_status": 529})
        assert "529" in _result_event_error(stdout)

    def test_the_last_result_decides_as_it_does_for_the_answer(self) -> None:
        """One rule for every reader of the run's outcome — its error, its structured answer,
        its cost: the LAST result event decides. The error reader used to remember the last
        ERROR instead, so a run whose final event was a success still read as failed, while
        the schema reader read that same success as the answer."""
        error = json.dumps({"type": "result", "is_error": True, "result": "API Error: 529"})
        success = json.dumps({"type": "result", "is_error": False, "result": "done",
                              "structured_output": {"findings": []}})

        assert _result_event_error(f"{error}\n{success}") == ""
        answer = agent_runner.schema_answer(f"{error}\n{success}", array_key="findings")
        assert answer.value == {"findings": []}
        # The control, the other way round.
        assert _result_event_error(f"{success}\n{error}") == "API Error: 529"
