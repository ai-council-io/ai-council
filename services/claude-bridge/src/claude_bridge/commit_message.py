"""Commit-message generation — pure prompt builder + event-stream extractor.

T8.1 from `knowledge/note/22e46db9d2f748d8b6475262d79d8eba` (P8 commit/push UX, ADR-024/025).

This module is the backend half of the workspace's "Generate Message"
button. It is intentionally split into two pieces with no glue:

1. ``build_commit_message_prompt`` — pure function. Takes a staged
   ``git diff``, an optional project commit-message convention, and an
   optional list of recent commit messages, and returns the one-shot
   prompt to send to the chosen vendor runner.

2. ``extract_commit_message_from_events`` — async helper that drains a
   ``Runner.run_turn(...)`` event stream and returns the final commit
   message text. Strips wrapping triple-backtick fences if the model
   produced them. Raises ``CommitMessageGenerationError`` on stream
   problems (model error, deadlock-prone permission/question events,
   stream ended without ``turn_complete``) and on a reply that is not an
   answer (empty, or a refusal — see ``llm_output``).

The wiring layer — fetching the staged diff via ``council-agent.Exec``,
loading a project ``commit-message-format`` convention from the graph,
spawning a short-lived runner — lands in T8.2 along with the REST
endpoint and UI bottom bar. Keeping prompt assembly pure means the same
helper is reused regardless of which vendor backend (Claude / Codex /
Gemini) the task is configured with.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from claude_bridge.llm_output import unusable_reason

if TYPE_CHECKING:
    from claude_bridge.protocol import ServerMessage


# Diff size cap before truncation. Picked empirically — Claude Sonnet,
# Codex GPT-5, and Gemini 2.5 all comfortably ingest ~8 KB of diff plus
# the surrounding framing without context pressure on a one-shot. Bigger
# diffs rarely improve commit-message quality (the model latches onto
# the first hunk anyway) and they linearly inflate cost/latency on every
# "Generate Message" click.
DEFAULT_DIFF_CHAR_LIMIT = 8000


_FALLBACK_CONVENTION = (
    "Format the message according to Conventional Commits 1.0.0:\n"
    "  <type>(<optional scope>): <imperative summary>\n"
    "  <blank line>\n"
    "  <optional body explaining what and why, not how>\n"
    "Allowed types: feat, fix, chore, docs, refactor, test, perf.\n"
    "Header MUST be in imperative mood, capitalized, no trailing period,\n"
    "and stay under 72 characters."
)


_TASK_INSTRUCTION = (
    "Write a commit message for the staged changes shown below.\n"
    "\n"
    "Output ONLY the commit message — no preface, no explanation, no "
    "code fence. The very first line is the commit header.\n"
    "\n"
    "Body is REQUIRED unless the diff is a trivial change (≤1 file AND "
    "≤10 changed lines). The body must:\n"
    "  • follow the header after one blank line;\n"
    "  • explain WHAT was added/changed and WHY (never HOW);\n"
    "  • when the diff touches multiple files or adds multiple distinct "
    "units, enumerate them as a bullet list with one line per unit "
    "describing its purpose;\n"
    "  • close with a short rationale paragraph if the «why» is not "
    "obvious from the file list.\n"
    "\n"
    "Line-break rules for the body — read carefully, this is the most "
    "common mistake:\n"
    "  • Do NOT hard-wrap text inside a sentence at any column. Modern "
    "renderers (GitHub, GitLab, the workspace UI) soft-wrap; hard "
    "breaks mid-sentence show up as visible discontinuities.\n"
    "  • Each paragraph is one continuous line — no internal `\\n`.\n"
    "  • Each bullet is one continuous line — no internal `\\n`.\n"
    "  • The only `\\n`s allowed: one blank line between header and "
    "body, one blank line between paragraphs, one `\\n` per bullet "
    "(after its last char).\n"
    "\n"
    "Example shape for a multi-file change (note: every paragraph and "
    "every bullet is a single unbroken line — do NOT mimic any wrapping "
    "you see in your terminal display of this prompt):\n"
    "\n"
    "  feat(scope): add three math utility modules\n"
    "\n"
    "  Adds standalone helpers for common geometry and arithmetic checks used by upcoming validation scripts.\n"
    "\n"
    "  - foo.py — detects parallel lines via cross-product check.\n"
    "  - bar.py — computes factorial with negative-input guard.\n"
    "  - baz.py — derives triangle area from three coordinates.\n"
    "\n"
    "  Each module is runnable as a script and ships with example invocations in __main__.\n"
    "\n"
    "Use the same shape as the example above; do NOT copy its text."
)


def build_commit_message_prompt(
    *,
    diff: str,
    convention_text: str | None = None,
    recent_commits: list[str] | None = None,
    max_diff_chars: int = DEFAULT_DIFF_CHAR_LIMIT,
) -> str:
    """Assemble the one-shot prompt for commit-message generation.

    Args:
        diff: ``git diff --staged`` output. Must be non-empty after
            stripping whitespace, otherwise ``ValueError`` — there is
            nothing to summarise.
        convention_text: Project's ``commit-message-format`` convention
            (free text). When supplied, it replaces the built-in
            Conventional Commits paragraph so the model gets exactly one
            rule to follow. ``None`` or whitespace-only falls back to
            Conventional Commits 1.0.0.
        recent_commits: Optional list of recent commit messages from the
            same repo, used as a style reference. Empty list and ``None``
            both omit the section entirely.
        max_diff_chars: Truncation limit for the embedded diff. Anything
            longer is sliced to ``max_diff_chars`` characters with an
            explicit ``[diff truncated …]`` notice appended.
    """
    if not diff.strip():
        msg = "diff must be non-empty (nothing to summarise)"
        raise ValueError(msg)

    sections: list[str] = [_TASK_INSTRUCTION]

    convention_block = (
        convention_text.strip() if convention_text and convention_text.strip() else None
    )
    if convention_block is not None:
        sections.append("Project commit-message convention:\n" + convention_block)
    else:
        sections.append(_FALLBACK_CONVENTION)

    if recent_commits:
        joined = "\n".join(f"- {msg}" for msg in recent_commits)
        sections.append(
            "Recent commits in this repository (for style reference, not for "
            "verbatim copying):\n" + joined
        )

    truncated_diff, was_truncated = _truncate_diff(diff, max_diff_chars)
    diff_block = "Staged diff:\n" + truncated_diff.strip()
    if was_truncated:
        diff_block += (
            f"\n\n[diff truncated to {max_diff_chars} characters; "
            f"original length was {len(diff)} characters]"
        )
    sections.append(diff_block)

    return "\n\n".join(sections)


def _truncate_diff(diff: str, max_chars: int) -> tuple[str, bool]:
    """Return ``(text, was_truncated)``. Truncation slices from the end."""
    if len(diff) <= max_chars:
        return diff, False
    return diff[:max_chars], True


# ---------------------------------------------------------------------------
# Event-stream extraction
# ---------------------------------------------------------------------------


class CommitMessageGenerationError(RuntimeError):
    """Raised when the runner stream cannot produce a commit message.

    Cases:
    - The runner emitted an ``error`` event (model API failed, etc.).
    - The runner emitted a ``permission_request`` or ``question_raised``
      — both deadlock a one-shot caller that has no UI to answer them.
    - The stream ended without ``turn_complete`` — runner crashed
      mid-turn or the subprocess died.
    - The accumulated text is not an answer — empty after stripping, or
      a refusal (``llm_output.unusable_reason``). The cause travels in
      the message: the caller turns it straight into the ``RpcResponse.
      error`` the person reading the commit bar sees.
    """


async def extract_commit_message_from_events(
    events: AsyncIterator[ServerMessage],
) -> str:
    """Drain a runner's event stream into the final commit message text.

    Concatenates ``text_delta`` payloads in order, stops on
    ``turn_complete`` and returns the result. Strips surrounding
    whitespace and a single wrapping triple-backtick fence (with or
    without a language tag) — leaves inline ``` `code` ``` backticks
    inside the body untouched.

    Raises ``CommitMessageGenerationError`` for the failure modes listed
    on the exception class.
    """
    chunks: list[str] = []
    saw_turn_complete = False

    async for event in events:
        event_type = event["type"]
        if event_type == "text_delta":
            chunks.append(event["text"])  # type: ignore[typeddict-item]
        elif event_type == "turn_complete":
            saw_turn_complete = True
            break
        elif event_type == "error":
            code = event["code"]  # type: ignore[typeddict-item]
            message = event["message"]  # type: ignore[typeddict-item]
            err = f"runner emitted error ({code}): {message}"
            raise CommitMessageGenerationError(err)
        elif event_type == "permission_request":
            err = (
                "runner emitted permission_request during one-shot "
                "commit-message generation — no UI is attached, refusing"
            )
            raise CommitMessageGenerationError(err)
        elif event_type == "question_raised":
            err = (
                "runner emitted question_raised during one-shot "
                "commit-message generation — no UI is attached, refusing"
            )
            raise CommitMessageGenerationError(err)
        # All other event types (session_init, session_started,
        # tool_start, tool_result, thinking_delta, warning,
        # rate_limit_status) are intentionally ignored — they're either
        # informational or tool-execution chatter that doesn't belong
        # in the commit message.

    if not saw_turn_complete:
        err = "runner stream ended without turn_complete"
        raise CommitMessageGenerationError(err)

    raw = "".join(chunks).strip()
    cleaned = _strip_wrapping_fence(raw).strip()
    # The boundary check, not a second opinion on it: whether a reply is an ANSWER is decided in
    # one place for every site that turns model prose into machine input (`llm_output`). Before
    # this, the two conditions here were "the stream reached turn_complete" and "the text is not
    # empty" — and a refusal passes both, so "I'm sorry, I can't help with that" became the
    # draft sitting in the workspace's commit bar with no sign anything had gone wrong.
    reason = unusable_reason(cleaned)
    if reason:
        err = f"the runner produced no usable commit message: {reason}"
        raise CommitMessageGenerationError(err)
    return cleaned


def _strip_wrapping_fence(text: str) -> str:
    """Strip a single outer ``` fence (with optional language tag).

    Leaves inline backticks inside the body alone. Only acts when the
    text starts with ``` on its own line and ends with ``` on its own
    line; anything else is returned unchanged so we don't accidentally
    eat real content.
    """
    if not text.startswith("```"):
        return text

    first_newline = text.find("\n")
    if first_newline == -1:
        # Single-line " ```feat: x ``` " — bail rather than guess.
        return text

    # Header line is "```" or "```<lang>"; both are acceptable to strip.
    header = text[: first_newline].strip()
    if header != "```" and not header.startswith("```"):
        return text

    body = text[first_newline + 1 :]
    if not body.rstrip().endswith("```"):
        return text

    closing_idx = body.rstrip().rfind("```")
    return body[:closing_idx].rstrip()
