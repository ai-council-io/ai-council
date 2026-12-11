"""The publish surface reads the review's answer about lines, and only the answer.

ADR-162 puts a finding on its line of the merge request when it can go there. Which
finding CAN is one rule — `review_service.domain.line_placement.not_on_a_line_because`
— and the review state carries its answer per finding
(`ReviewFinding.not_on_a_line_because`). The page reads that answer to decide what it
offers as a line comment, and prints it beside each finding left in the note;
review-service applies the same rule to the STORED review before posting.

Three facts, each checked here:

    publishing exists, answer unread    the page offers lines by a rule of its own, or
                                        none, and the person approving the note is not
                                        told why a finding is not on its line  -> FAIL
    publishing gone, answer still read  the render explains a button nobody can press,
                                        and the field's paragraph is stale  -> FAIL
    the page reads `comment_form`       one INPUT of the rule read as if it were the
                                        answer: the page offers a line comment the server
                                        then refuses  -> FAIL

## What this cannot check

Whether the words are right, or whether what is shown is what is sent. Both are pinned
by `PublishFindingsControl.test.tsx`, which drives the control and compares what was
SENT against what was RENDERED, for the note and for every line comment.

## History

Replaces `test_comment_form_is_read_wherever_publishing_exists.py`. Its premise — the
note counts the findings that lost their anchor, reading `comment_form` — expired with
ADR-162, when a finding that can hang on its line started to go there.
"""
from __future__ import annotations

import re
from pathlib import Path

UI_SRC = Path(__file__).resolve().parents[3] / "ui" / "src"

#: The publish route as the UI must spell it: a caller cannot reach the endpoint
#: without naming it.
_PUBLISH_ROUTE = re.compile(r"review-comments")

#: A READ of a field — a property access on some finding. The interface declares the
#: field with no dot before it, so the declaration and the prose about it are not reads.
_READS_THE_ANSWER = re.compile(r"\.not_on_a_line_because\b")
_READS_COMMENT_FORM = re.compile(r"\.comment_form\b")


def _ui_files() -> list[Path]:
    return sorted(p for p in UI_SRC.rglob("*.ts*") if ".test." not in p.name)


def _matching(pattern: re.Pattern[str]) -> list[str]:
    return [
        p.relative_to(UI_SRC).as_posix()
        for p in _ui_files()
        if pattern.search(p.read_text(encoding="utf-8"))
    ]


def test_the_sweep_reads_the_ui_tree_at_all() -> None:
    """The floor. A sweep that finds no files is green for the same reason a
    clean tree is, and this one walks a directory it does not own."""
    found = _ui_files()
    assert len(found) >= 50, (
        f"only {len(found)} files found under {UI_SRC} — the sweep is reading "
        "the wrong tree, not the tree reading clean"
    )


def test_the_patterns_recognise_a_read() -> None:
    """The control for the two gates below: a pattern that matches nothing passes both."""
    assert _READS_THE_ANSWER.search("const why = finding.not_on_a_line_because || head")
    assert _READS_COMMENT_FORM.search("f.comment_form === 'INLINE'")
    assert not _READS_COMMENT_FORM.search("  comment_form: string")


def test_publishing_and_the_answer_stand_or_fall_together() -> None:
    publishers = _matching(_PUBLISH_ROUTE)
    readers = _matching(_READS_THE_ANSWER)

    if publishers:
        assert readers, (
            "a UI surface publishes to a merge request but nothing reads "
            "`not_on_a_line_because`, so the page cannot offer a line comment where the "
            "server will place one, nor say why a finding stays in the note. Read it in "
            "`publish-plan.ts` (see the paragraph at the field's declaration in "
            f"ui/src/features/review/api/use-review-state.ts). publishers: {publishers}"
        )
        return

    assert not readers, (
        "nothing publishes any more, so `not_on_a_line_because` explains an action that "
        f"does not exist and the paragraph at its declaration is stale. readers: {readers}"
    )


def test_the_page_does_not_restate_the_rule() -> None:
    readers = _matching(_READS_COMMENT_FORM)

    assert not readers, (
        "the page reads `comment_form`, one input of the placement rule, as if it were "
        "the answer. The rule lives in review-service and its answer arrives as "
        "`not_on_a_line_because`; a second copy here drifts, and the drift shows as a "
        f"line comment offered in the preview that the server refuses. readers: {readers}"
    )
