"""Unit tests for the run_suggest_branch_name activity.

Third service job on the host ``agent-job-worker`` — but unlike ingest/distill
(batch, MCP-writing, owner-token) this is a synchronous ONE-SHOT text generation
behind the New Task dialog's «suggest branch name» button. The ONLY boundary
mocked is ``agent_runner.run_agent`` (scripted stream-json stdout). The activity
RAISES on failure (there is exactly one item and the caller waits inline), so
both the happy path and each failure mode are asserted through the raise.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from agent_job_worker import agent_runner
from agent_job_worker.activities import branch_name as mod
from agent_job_worker.agent_runner import AgentOutcome
from ai_council_shared.agent_job_contract import BranchNameInput

from tests.unit.model_output_corpus import MEASURED_REFUSALS


def _stdout_with_text(text: str) -> str:
    """Wrap ``text`` in a stream-json assistant line the way the real
    ``claude -p`` output carries the model's reply."""
    event = {
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": text}]},
    }
    return json.dumps(event) + "\n"


# ---------------------------------------------------------------------------
# build_branch_name_prompt
# ---------------------------------------------------------------------------


class TestBuildBranchNamePrompt:
    def test_embeds_task_title_verbatim(self) -> None:
        prompt = mod.build_branch_name_prompt("Add OAuth login")
        assert "Add OAuth login" in prompt

    def test_asks_for_branch_name_only(self) -> None:
        lower = mod.build_branch_name_prompt("Add OAuth login").lower()
        assert "only" in lower
        assert "branch name" in lower

    def test_pins_git_ref_charset_and_prefix(self) -> None:
        prompt = mod.build_branch_name_prompt("Add OAuth login")
        assert "feature/" in prompt
        assert "No spaces" in prompt

    def test_empty_title_raises(self) -> None:
        with pytest.raises(mod.BranchNameError, match="task_title"):
            mod.build_branch_name_prompt("")

    def test_whitespace_only_title_raises(self) -> None:
        with pytest.raises(mod.BranchNameError, match="task_title"):
            mod.build_branch_name_prompt("   \n\t ")

    def test_very_long_title_is_truncated(self) -> None:
        title = "word " * 200
        prompt = mod.build_branch_name_prompt(title)
        assert title.strip() not in prompt
        assert "word word word" in prompt


# ---------------------------------------------------------------------------
# extract_branch_name
# ---------------------------------------------------------------------------


class TestExtractBranchName:
    def test_returns_single_line(self) -> None:
        assert mod.extract_branch_name(_stdout_with_text("feature/add-oauth-login")) == (
            "feature/add-oauth-login"
        )

    def test_takes_first_line_of_multiline(self) -> None:
        stdout = _stdout_with_text("feature/x\n\nRationale: matches the task.")
        assert mod.extract_branch_name(stdout) == "feature/x"

    def test_strips_wrapping_fence(self) -> None:
        stdout = _stdout_with_text("```\nfeature/add-oauth-login\n```")
        assert mod.extract_branch_name(stdout) == "feature/add-oauth-login"

    def test_strips_surrounding_whitespace(self) -> None:
        stdout = _stdout_with_text("\n  feature/x  \n")
        assert mod.extract_branch_name(stdout) == "feature/x"

    def test_empty_raises(self) -> None:
        with pytest.raises(mod.BranchNameError, match="empty"):
            mod.extract_branch_name(_stdout_with_text("   "))

    def test_only_blank_lines_raises(self) -> None:
        with pytest.raises(mod.BranchNameError, match="empty"):
            mod.extract_branch_name(_stdout_with_text("\n\n  \n"))

    def test_no_assistant_text_raises(self) -> None:
        stdout = json.dumps({"type": "result", "total_cost_usd": 0.1}) + "\n"
        with pytest.raises(mod.BranchNameError, match="empty"):
            mod.extract_branch_name(stdout)

    def test_a_preamble_does_not_eat_the_answer(self) -> None:
        """Measured live: the model prefaces the name and the real answer is on the NEXT line.

        Taking the first NON-EMPTY line made the preface the branch name and silently threw the
        answer away. A branch name contains no whitespace; a sentence does.
        """
        stdout = _stdout_with_text("Sure! Here you go:\nfeat/real-name")
        assert mod.extract_branch_name(stdout) == "feat/real-name"

    def test_prose_only_raises_rather_than_becoming_a_name(self) -> None:
        stdout = _stdout_with_text("I think a good name would be something about auth.")
        with pytest.raises(mod.BranchNameError):
            mod.extract_branch_name(stdout)


# The five refusals measured against the live sanitizer on 2026-08-15. Every one of them was
# accepted: `sanitizeBranchName` launders them into legal git refs
# (`I'm sorry, I can't help with that.` -> `i-m-sorry-i-can-t-help-with-that`) and the dialog
# then reports «draft ready». The client-side `draftUnusable` flag never fires, because it only
# catches a draft that collapses to EMPTY and a refusal is made of latin letters.
_MEASURED_REFUSALS = [
    "I'm sorry, I can't help with that.",
    "I cannot generate a branch name for this task.",
    "As an AI, I am unable to comply.",
    "Unfortunately, I do not have enough context.",
    "I'm unable to suggest a name for this.",
]


class TestARefusalIsNeverABranchName:
    """The defect this job actually had, and the one a user could see.

    This is the single job where a human is watching: they click «suggest», wait, and get a
    name. Before this validator the name could be the model's apology.
    """

    @pytest.mark.parametrize("refusal", MEASURED_REFUSALS)
    def test_each_refusal_the_live_substrate_produced_is_rejected(self, refusal: str) -> None:
        """The corpus measured 2026-08-19 on `claude -p` itself (AF-142), shared with the other
        two sites so one detector is held to one set of evidence.

        The list above it was written by hand against the SANITIZER — it proves what the client
        does with a refusal, not what the model actually says. Five of the six replies here went
        unrecognised before that measurement, three of them in Russian.
        """
        value, problem = mod.validate_branch_name(_stdout_with_text(refusal))

        assert value is None
        assert problem is not None
        assert "refus" in problem.lower()

    @pytest.mark.parametrize("refusal", _MEASURED_REFUSALS)
    def test_each_measured_refusal_is_rejected(self, refusal: str) -> None:
        value, problem = mod.validate_branch_name(_stdout_with_text(refusal))
        assert value is None
        assert problem is not None
        assert "refus" in problem.lower()

    def test_the_refusal_reason_beats_the_generic_one(self) -> None:
        """«The model refused» is actionable; «no usable line» sends the reader looking at us."""
        _value, problem = mod.validate_branch_name(_stdout_with_text(_MEASURED_REFUSALS[0]))
        assert problem is not None
        assert "refus" in problem.lower()

    def test_a_real_name_still_passes(self) -> None:
        value, problem = mod.validate_branch_name(_stdout_with_text("feature/add-oauth-login"))
        assert (value, problem) == ("feature/add-oauth-login", None)

    def test_a_name_that_merely_mentions_sorry_is_not_a_refusal(self) -> None:
        """The refusal pattern is anchored at the START for exactly this reason."""
        value, problem = mod.validate_branch_name(_stdout_with_text("fix/sorry-state-handling"))
        assert (value, problem) == ("fix/sorry-state-handling", None)

    def test_an_empty_answer_reports_emptiness_not_refusal(self) -> None:
        _value, problem = mod.validate_branch_name(_stdout_with_text("   "))
        assert problem is not None
        assert "empty" in problem.lower()


# ---------------------------------------------------------------------------
# run_suggest_branch_name activity
# ---------------------------------------------------------------------------


def _capture_spawn(store: dict[str, Any], *outcomes: AgentOutcome) -> Any:
    """Stub the SUBPROCESS, not the runner.

    Patching `run_agent` would skip the validator and the correction — the very things this job
    now depends on, so a test that stubbed it would pass on a build where both were removed.
    The subprocess is the only true external boundary here, so that is what may be replaced.
    """
    calls: list[dict[str, Any]] = []
    store["calls"] = calls

    async def fake(**kwargs: Any) -> AgentOutcome:
        calls.append(kwargs)
        store.update(kwargs)
        return outcomes[min(len(calls) - 1, len(outcomes) - 1)]

    return fake


@pytest.mark.asyncio
class TestRunSuggestBranchName:
    async def test_happy_path_returns_name(self, monkeypatch: pytest.MonkeyPatch) -> None:
        store: dict[str, Any] = {}
        monkeypatch.setattr(
            agent_runner, "_spawn_agent",
            _capture_spawn(store, AgentOutcome(
                ok=True, stdout=_stdout_with_text("feature/add-oauth-login"),
            )),
        )
        result = await mod.run_suggest_branch_name(BranchNameInput(task_title="Add OAuth login"))
        assert result == "feature/add-oauth-login"
        assert len(store["calls"]) == 1, "a retry was spent on a valid answer"

    async def test_no_tools_no_mcp_posture(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The one-shot must run with NO tool allowlist and NO MCP config — pure
        generation. A tool call here would be noise (bridge oneshot lesson)."""
        store: dict[str, Any] = {}
        monkeypatch.setattr(
            agent_runner, "_spawn_agent",
            _capture_spawn(store, AgentOutcome(ok=True, stdout=_stdout_with_text("feature/x"))),
        )
        await mod.run_suggest_branch_name(BranchNameInput(task_title="Add OAuth login"))
        assert store["allowed_tools"] == ""
        assert store["mcp_config_path"] == ""
        # The prompt carries the task title.
        assert "Add OAuth login" in store["prompt"]

    async def test_run_failure_raises_with_cause(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            agent_runner, "_spawn_agent",
            _capture_spawn({}, AgentOutcome(ok=False, error="agent run timed out")),
        )
        with pytest.raises(mod.BranchNameError, match="timed out"):
            await mod.run_suggest_branch_name(BranchNameInput(task_title="Add OAuth login"))

    async def test_empty_output_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            agent_runner, "_spawn_agent",
            _capture_spawn({}, AgentOutcome(ok=True, stdout=_stdout_with_text("  "))),
        )
        with pytest.raises(mod.BranchNameError, match="empty"):
            await mod.run_suggest_branch_name(BranchNameInput(task_title="Add OAuth login"))

    async def test_empty_title_raises_before_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        called = {"n": 0}

        async def fake(**_k: Any) -> AgentOutcome:
            called["n"] += 1
            return AgentOutcome(ok=True, stdout="")

        monkeypatch.setattr(agent_runner, "_spawn_agent", fake)
        with pytest.raises(mod.BranchNameError, match="task_title"):
            await mod.run_suggest_branch_name(BranchNameInput(task_title="   "))
        assert called["n"] == 0  # no LLM run spent on an empty title

    async def test_a_refusal_is_corrected_rather_than_returned_as_a_name(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The acceptance case for this job.

        Before the validator, the first answer WAS the result: the sanitizer turned it into
        `i-m-sorry-i-can-t-help-with-that` and the dialog called it a ready draft. A mutant that
        drops the correction returns the refusal and fails here.
        """
        store: dict[str, Any] = {}
        monkeypatch.setattr(
            agent_runner, "_spawn_agent",
            _capture_spawn(
                store,
                AgentOutcome(ok=True, stdout=_stdout_with_text("I'm sorry, I can't help.")),
                AgentOutcome(ok=True, stdout=_stdout_with_text("feature/add-oauth-login")),
            ),
        )
        job = BranchNameInput(task_title="Add OAuth login")
        assert await mod.run_suggest_branch_name(job) == "feature/add-oauth-login"
        assert len(store["calls"]) == 2

    async def test_the_retry_is_told_what_was_wrong(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Otherwise it is a repeat, and at temperature 0.1 a repeat lands the same way."""
        store: dict[str, Any] = {}
        monkeypatch.setattr(
            agent_runner, "_spawn_agent",
            _capture_spawn(
                store,
                AgentOutcome(ok=True, stdout=_stdout_with_text("I'm sorry, I can't help.")),
                AgentOutcome(ok=True, stdout=_stdout_with_text("feature/x")),
            ),
        )
        await mod.run_suggest_branch_name(BranchNameInput(task_title="Add OAuth login"))
        second = store["calls"][1]["prompt"]
        assert "refus" in second.lower()
        assert "I'm sorry, I can't help." in second
        assert "Add OAuth login" in second, "the retry lost the request it was answering"

    async def test_a_model_that_only_refuses_raises_naming_the_refusal(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Failing closed beats returning an apology as a branch name."""
        store: dict[str, Any] = {}
        monkeypatch.setattr(
            agent_runner, "_spawn_agent",
            _capture_spawn(store, AgentOutcome(
                ok=True, stdout=_stdout_with_text("I'm sorry, I can't help."),
            )),
        )
        with pytest.raises(mod.BranchNameError, match="refus"):
            await mod.run_suggest_branch_name(BranchNameInput(task_title="Add OAuth login"))
        assert len(store["calls"]) == 2, "the one allowed correction was not attempted"


def test_activity_is_registered() -> None:
    """The registry auto-discovery must pick this job up so the worker advertises
    it (extension recipe: drop a module, zero shared-file edits)."""
    from agent_job_worker.registry import collect_host_activities

    names = [getattr(a, "__name__", "") for a in collect_host_activities()]
    assert "run_suggest_branch_name" in names
