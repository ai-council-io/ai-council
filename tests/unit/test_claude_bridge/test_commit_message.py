"""Tests for commit-message LLM prompt builder + event-stream extractor.

T8.1 from `knowledge/note/22e46db9d2f748d8b6475262d79d8eba` (P8 commit/push UX, ADR-024/025).

The module under test (`claude_bridge.commit_message`) is pure-Python:
no subprocess, no network. The builder assembles the one-shot prompt
from a staged diff plus an optional project commit-message convention
(falls back to Conventional Commits 1.0.0 when absent). The extractor
drains a Runner's `ServerMessage` stream into the final commit-message
text — used by T8.2's Commit UI bottom bar to surface a single-line
draft after a short LLM round-trip.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from claude_bridge.commit_message import (
    DEFAULT_DIFF_CHAR_LIMIT,
    CommitMessageGenerationError,
    build_commit_message_prompt,
    extract_commit_message_from_events,
)
from claude_bridge.protocol import (
    ErrorResponse,
    PermissionRequestResponse,
    QuestionRaisedResponse,
    RateLimitStatusResponse,
    ServerMessage,
    SessionStartedResponse,
    TextDeltaResponse,
    ThinkingDeltaResponse,
    ToolResultResponse,
    ToolStartResponse,
    TurnCompleteResponse,
    WarningResponse,
)

from tests.unit.model_output_corpus import INVENTED_CLASSICS, MEASURED_REFUSALS


def _async_events(events: list[ServerMessage]) -> AsyncIterator[ServerMessage]:
    """Wrap a list of events into an async iterator for the extractor."""

    async def _gen() -> AsyncIterator[ServerMessage]:
        for event in events:
            yield event

    return _gen()


# ---------------------------------------------------------------------------
# build_commit_message_prompt
# ---------------------------------------------------------------------------


SAMPLE_DIFF = """\
diff --git a/foo.py b/foo.py
@@ -1,3 +1,3 @@
-def hello():
-    return 'world'
+def hello() -> str:
+    return 'world'
"""


class TestBuildCommitMessagePromptBasics:
    def test_prompt_includes_diff_verbatim(self) -> None:
        prompt = build_commit_message_prompt(diff=SAMPLE_DIFF)
        assert SAMPLE_DIFF.strip() in prompt

    def test_prompt_mentions_conventional_commits_in_fallback(self) -> None:
        """When no project convention is supplied, the built-in fallback
        instructs the model to follow Conventional Commits 1.0.0."""
        prompt = build_commit_message_prompt(diff=SAMPLE_DIFF)
        # Both the spec name and the canonical type list should appear so
        # that the LLM has unambiguous guidance even without a project
        # convention.
        assert "Conventional Commits" in prompt
        for commit_type in ("feat", "fix", "chore", "docs", "refactor", "test"):
            assert commit_type in prompt

    def test_prompt_asks_for_message_only_no_explanation(self) -> None:
        """The prompt must instruct the model to emit ONLY the message,
        no preface like 'Sure, here is the commit message:'."""
        prompt = build_commit_message_prompt(diff=SAMPLE_DIFF)
        lower = prompt.lower()
        # We don't pin the exact wording, but the intent must be there.
        assert "only" in lower
        assert "commit message" in lower

    def test_prompt_requires_body_for_non_trivial_changes(self) -> None:
        """For non-trivial diffs the prompt must explicitly demand a body —
        a 1-liner is not enough when the change touches multiple files or
        adds enough lines to need explanation. Without this directive the
        model defaults to a tepid header-only message even when the
        project convention says a body is required."""
        prompt = build_commit_message_prompt(diff=SAMPLE_DIFF)
        lower = prompt.lower()
        # Must spell out that body is required (not optional) outside the
        # trivial case.
        assert "body is required" in lower
        # Must direct the model toward enumeration when multiple files
        # are involved — that is the single biggest quality lever for
        # multi-file commits.
        assert "enumerate" in lower or "bullet" in lower

    def test_prompt_includes_multifile_example_shape(self) -> None:
        """A small canonical example anchors the model on the desired
        multi-line shape. Without it, single-line drift returns even with
        the convention text present."""
        prompt = build_commit_message_prompt(diff=SAMPLE_DIFF)
        # Any strong signal that an example is present — checking for
        # the literal "example" framing keeps the assertion robust to
        # wording tweaks.
        assert "example shape" in prompt.lower()
        # The example should not be a header-only message — it must
        # demonstrate body + bullets.
        assert "  - " in prompt or "  • " in prompt

    def test_prompt_forbids_mid_sentence_hard_wraps(self) -> None:
        """The model must NOT hard-wrap body text inside a sentence —
        modern renderers soft-wrap and hard breaks show up as visible
        discontinuities. Without an explicit instruction the model
        copies the wrap pattern from any example that has internal
        `\\n` mid-sentence (which the legacy git «72 char wrap» style
        uses). This test guards the directive."""
        prompt = build_commit_message_prompt(diff=SAMPLE_DIFF).lower()
        assert "do not hard-wrap" in prompt or "do not hard wrap" in prompt
        # The directive must mention the right unit so the model knows
        # what NOT to wrap inside.
        assert "sentence" in prompt

    def test_empty_diff_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="diff"):
            build_commit_message_prompt(diff="")

    def test_whitespace_only_diff_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="diff"):
            build_commit_message_prompt(diff="   \n\t\n")


class TestBuildCommitMessagePromptConvention:
    def test_project_convention_text_is_embedded(self) -> None:
        convention = (
            "Use prefix [TICKET-123] before the type. Header must be in "
            "imperative mood and must NOT exceed 72 characters."
        )
        prompt = build_commit_message_prompt(
            diff=SAMPLE_DIFF, convention_text=convention
        )
        assert convention in prompt

    def test_project_convention_overrides_fallback_section(self) -> None:
        """When a project convention is supplied, the built-in
        Conventional Commits paragraph must NOT also appear — the project
        rule wins, and dueling guidance confuses the model."""
        convention = "Single-line haiku, 17 syllables, no Conventional Commits prefix."
        prompt = build_commit_message_prompt(
            diff=SAMPLE_DIFF, convention_text=convention
        )
        assert convention in prompt
        # The fallback paragraph leads with the spec name + a list of
        # types — that header must not appear when the project supplies
        # its own rule.
        assert "Conventional Commits 1.0.0" not in prompt

    def test_blank_convention_text_is_treated_as_absent(self) -> None:
        """A whitespace-only convention text must not suppress the
        fallback (would otherwise leave the model with no rule)."""
        prompt = build_commit_message_prompt(
            diff=SAMPLE_DIFF, convention_text="   \n\t  "
        )
        assert "Conventional Commits" in prompt


class TestBuildCommitMessagePromptRecentCommits:
    def test_recent_commits_section_lists_each_message(self) -> None:
        recent = [
            "feat(workspace): add task table",
            "fix(forge): handle empty branch list",
            "chore(deps): bump tenacity to 9.x",
        ]
        prompt = build_commit_message_prompt(
            diff=SAMPLE_DIFF, recent_commits=recent
        )
        for msg in recent:
            assert msg in prompt

    def test_no_recent_commits_section_when_list_is_empty(self) -> None:
        prompt = build_commit_message_prompt(diff=SAMPLE_DIFF, recent_commits=[])
        # Heuristic: when no recent commits are supplied we omit the
        # "Recent commits" header entirely so the prompt stays terse.
        assert "Recent commits" not in prompt

    def test_no_recent_commits_section_when_argument_is_none(self) -> None:
        prompt = build_commit_message_prompt(
            diff=SAMPLE_DIFF, recent_commits=None
        )
        assert "Recent commits" not in prompt


class TestBuildCommitMessagePromptDiffTruncation:
    def test_long_diff_is_truncated_with_explicit_notice(self) -> None:
        # 2x the default limit — guarantees truncation.
        big_diff = "diff --git a/x b/x\n" + ("a" * (DEFAULT_DIFF_CHAR_LIMIT * 2))
        prompt = build_commit_message_prompt(diff=big_diff)
        # The full diff must NOT appear in the prompt …
        assert big_diff not in prompt
        # … but a truncation notice MUST, so the model knows it's
        # working from a partial view.
        assert "truncated" in prompt.lower()

    def test_diff_within_limit_is_kept_verbatim(self) -> None:
        prompt = build_commit_message_prompt(diff=SAMPLE_DIFF)
        assert "truncated" not in prompt.lower()

    def test_custom_diff_limit_honored(self) -> None:
        # Use a sentinel character that doesn't appear elsewhere in the
        # prompt template — counting it in the rendered prompt tells us
        # exactly how much of the diff body landed (insulated from any
        # future task-instruction wording change).
        sentinel = "Z"
        diff = "diff --git a/x b/x\n" + (sentinel * 200)
        prompt = build_commit_message_prompt(diff=diff, max_diff_chars=80)
        assert "truncated" in prompt.lower()
        # Tightening the limit must shrink the embedded slice — the
        # sentinel run in the rendered prompt must be ≤ the limit.
        assert prompt.count(sentinel) < 200


# ---------------------------------------------------------------------------
# extract_commit_message_from_events
# ---------------------------------------------------------------------------


def _text_delta(text: str) -> TextDeltaResponse:
    return TextDeltaResponse(type="text_delta", text=text)


def _turn_complete() -> TurnCompleteResponse:
    return TurnCompleteResponse(
        type="turn_complete", session_id="s1", duration_ms=42, usage={"models": [], "reported": False}
    )


class TestExtractCommitMessageFromEvents:
    @pytest.mark.asyncio
    async def test_concatenates_text_deltas_and_returns_after_turn_complete(
        self,
    ) -> None:
        events: list[ServerMessage] = [
            SessionStartedResponse(
                type="session_started", session_id="s1", model="claude-sonnet"
            ),
            _text_delta("feat(bridge): "),
            _text_delta("add commit "),
            _text_delta("message helper"),
            _turn_complete(),
        ]
        result = await extract_commit_message_from_events(_async_events(events))
        assert result == "feat(bridge): add commit message helper"

    @pytest.mark.asyncio
    async def test_strips_surrounding_whitespace(self) -> None:
        events: list[ServerMessage] = [
            _text_delta("\n\n  feat: add helper\n  "),
            _turn_complete(),
        ]
        result = await extract_commit_message_from_events(_async_events(events))
        assert result == "feat: add helper"

    @pytest.mark.asyncio
    async def test_strips_triple_backtick_fence_with_language_tag(self) -> None:
        # Some models wrap commit messages in ```text or ```markdown fences.
        events: list[ServerMessage] = [
            _text_delta("```text\nfeat: add helper\n```"),
            _turn_complete(),
        ]
        result = await extract_commit_message_from_events(_async_events(events))
        assert result == "feat: add helper"

    @pytest.mark.asyncio
    async def test_strips_triple_backtick_fence_without_language_tag(self) -> None:
        events: list[ServerMessage] = [
            _text_delta("```\nfeat: add helper\n```"),
            _turn_complete(),
        ]
        result = await extract_commit_message_from_events(_async_events(events))
        assert result == "feat: add helper"

    @pytest.mark.asyncio
    async def test_does_not_strip_inline_backticks_inside_message(self) -> None:
        # Inline `code` backticks in body must survive.
        body = "feat(api): rename `foo` to `bar`"
        events: list[ServerMessage] = [_text_delta(body), _turn_complete()]
        result = await extract_commit_message_from_events(_async_events(events))
        assert result == body

    @pytest.mark.asyncio
    async def test_ignores_non_text_events(self) -> None:
        events: list[ServerMessage] = [
            ToolStartResponse(
                type="tool_start", tool_use_id="t1", tool="Read", input={}
            ),
            ToolResultResponse(
                type="tool_result",
                tool_use_id="t1",
                content="some file content",
                is_error=False,
            ),
            ThinkingDeltaResponse(type="thinking_delta", text="let me think"),
            RateLimitStatusResponse(
                type="rate_limit_status",
                status="allowed",
                rate_limit_type="five_hour",
                resets_at=0,
                is_using_overage=False,
                overage_disabled_reason="",
            ),
            WarningResponse(
                type="warning", message="something", code="hook_failed"
            ),
            _text_delta("feat: x"),
            _turn_complete(),
        ]
        result = await extract_commit_message_from_events(_async_events(events))
        assert result == "feat: x"

    @pytest.mark.asyncio
    async def test_error_event_raises_generation_error(self) -> None:
        events: list[ServerMessage] = [
            _text_delta("partial"),
            ErrorResponse(
                type="error", message="model unavailable", code="api_error"
            ),
        ]
        with pytest.raises(CommitMessageGenerationError) as ei:
            await extract_commit_message_from_events(_async_events(events))
        # Error code + message must surface to the caller — UI shows them.
        assert "api_error" in str(ei.value)
        assert "model unavailable" in str(ei.value)

    @pytest.mark.asyncio
    async def test_permission_request_aborts_generation(self) -> None:
        """A short one-shot for commit-message generation must NEVER need
        permission. If a permission_request slips through, surface it as
        an error so the caller doesn't deadlock waiting for an answer."""
        events: list[ServerMessage] = [
            PermissionRequestResponse(
                type="permission_request",
                request_id="r1",
                prompt="run rm -rf?",
                destructive=True,
            ),
        ]
        with pytest.raises(CommitMessageGenerationError, match="permission"):
            await extract_commit_message_from_events(_async_events(events))

    @pytest.mark.asyncio
    async def test_question_raised_aborts_generation(self) -> None:
        """Same story as permission_request — a one-shot has no chance to
        answer, so a `question_raised` is treated as a hard failure."""
        events: list[ServerMessage] = [
            QuestionRaisedResponse(
                type="question_raised",
                question_id="q1",
                question="what should I do?",
            ),
        ]
        with pytest.raises(CommitMessageGenerationError, match="question"):
            await extract_commit_message_from_events(_async_events(events))

    @pytest.mark.asyncio
    async def test_stream_ends_without_turn_complete_raises(self) -> None:
        events: list[ServerMessage] = [_text_delta("feat: x")]
        with pytest.raises(
            CommitMessageGenerationError, match="without turn_complete"
        ):
            await extract_commit_message_from_events(_async_events(events))

    @pytest.mark.asyncio
    async def test_empty_message_raises(self) -> None:
        events: list[ServerMessage] = [_text_delta("   "), _turn_complete()]
        with pytest.raises(CommitMessageGenerationError, match="no text"):
            await extract_commit_message_from_events(_async_events(events))

    @pytest.mark.asyncio
    async def test_only_turn_complete_raises(self) -> None:
        events: list[ServerMessage] = [_turn_complete()]
        with pytest.raises(CommitMessageGenerationError, match="no text"):
            await extract_commit_message_from_events(_async_events(events))


class TestARefusalIsNotADraft:
    """AF-138. The extractor used to ask two questions — did the stream complete, is the text
    non-empty — and a refusal answers yes to both, so it landed in the workspace's commit bar
    looking exactly like a message the model had written.

    Measured 2026-08-19 on this product's own one-shot configuration: asked for a commit
    message it could not produce, the CLI replied «Не могу — сообщение коммита пришлось бы
    выдумать.» That reply is in the corpus below.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("refusal", MEASURED_REFUSALS + INVENTED_CLASSICS)
    async def test_a_refusal_is_a_named_generation_error(self, refusal: str) -> None:
        events: list[ServerMessage] = [_text_delta(refusal), _turn_complete()]

        with pytest.raises(CommitMessageGenerationError, match="refused"):
            await extract_commit_message_from_events(_async_events(events))

    @pytest.mark.asyncio
    async def test_a_refusal_inside_a_fence_is_caught_too(self) -> None:
        """The fence is stripped BEFORE the check, so wrapping a refusal cannot smuggle it in."""
        events: list[ServerMessage] = [
            _text_delta("```\nI'm sorry, I can't help with that.\n```"),
            _turn_complete(),
        ]

        with pytest.raises(CommitMessageGenerationError, match="refused"):
            await extract_commit_message_from_events(_async_events(events))

    @pytest.mark.asyncio
    async def test_the_control_case_a_real_short_message_still_passes(self) -> None:
        """The control the audit item names: a genuinely short commit message must survive."""
        events: list[ServerMessage] = [
            _text_delta("fix(ui): Close the modal on Escape"),
            _turn_complete(),
        ]

        assert (
            await extract_commit_message_from_events(_async_events(events))
            == "fix(ui): Close the modal on Escape"
        )

    @pytest.mark.asyncio
    async def test_a_message_whose_body_admits_a_limit_still_passes(self) -> None:
        """Only the OPENING is judged. A commit body that says something could not be done is
        a normal commit body, and the audit's own repository is full of them."""
        message = (
            "fix(agent): Name a refusal instead of drafting it\n\n"
            "The extractor could not tell a refusal from a message, so it drafted one."
        )
        events: list[ServerMessage] = [_text_delta(message), _turn_complete()]

        assert await extract_commit_message_from_events(_async_events(events)) == message
