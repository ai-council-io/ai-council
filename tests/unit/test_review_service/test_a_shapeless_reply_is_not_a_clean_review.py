"""The WHOLE-reply reader, on the inputs where "nothing" and "unreadable" diverge.

`read_findings` already keeps that distinction per ITEM — `dropped` counts every
entry it could not read, with its cause. `read_reply` is the same discipline one
level up, and until it existed the level was missing: a reply that carried no
findings array at all had to be read as zero items, which files as "reviewed, no
concerns" over an answer nobody could parse.

Every test below is an input where a reader that skipped the shape check answers
differently. The pairing that matters is the first two: prose and `{"findings":[]}`
both end with no findings, and they mean opposite things.
"""

from __future__ import annotations

import json

from ai_council_shared.agent_job_contract import REVIEW_FINDINGS_KEY
from review_service.domain.reply import (
    ReadReply,
    UnreadableReply,
    read_reply,
)


def _item(**overrides: object) -> dict[str, object]:
    item: dict[str, object] = {
        "file": "src/api.py",
        "quote": "cursor.execute(sql)",
        "comment": "the gateway reaches the database directly",
        "category": "layering",
        "severity": "high",
    }
    item.update(overrides)
    return item


def _reply(*items: object) -> str:
    return json.dumps({REVIEW_FINDINGS_KEY: list(items)})


# --- the pair that must not collapse -----------------------------------------


def test_prose_where_an_object_was_asked_for_is_unreadable() -> None:
    """Not an empty review.

    The model was told to answer with one object and nothing else. A paragraph is
    an ANSWER — the refusal judge lets it through, correctly — and it carries no
    findings. Reading that as zero findings makes it indistinguishable from the
    test below, which is the strongest claim this system makes.
    """
    read = read_reply("I looked at the change and it seems reasonable overall.")

    assert isinstance(read, UnreadableReply)
    assert "not a clean result" in read.reason


def test_an_explicitly_empty_array_is_an_ordinary_clean_review() -> None:
    """The control, and the reason the case above cannot simply be "no findings".

    `{"findings": []}` is what the prompt asks for when the change breaks nothing.
    A reader that refused it would spend a correction asking the model to find
    something, which is how a review starts inventing.
    """
    read = read_reply(_reply())

    assert isinstance(read, ReadReply)
    assert read.findings == ()
    assert read.dropped == {}


# --- the shape is found the way the validator found it -----------------------


def test_a_findings_array_wrapped_in_prose_is_still_found() -> None:
    """Models narrate. The scanner takes objects out of surrounding text, and the
    activity's own validator accepted the reply on exactly that basis — a reader
    stricter than the validator would reject replies the far side already passed."""
    read = read_reply(
        "Here is my review:\n\n" + _reply(_item()) + "\n\nHope that helps.")

    assert isinstance(read, ReadReply)
    assert len(read.findings) == 1
    assert read.findings[0].file_path == "src/api.py"


def test_a_fenced_reply_is_read() -> None:
    """A ```json fence is the most common wrapper a model adds unasked."""
    read = read_reply("```json\n" + _reply(_item()) + "\n```")

    assert isinstance(read, ReadReply)
    assert len(read.findings) == 1


def test_the_corrected_answer_wins_over_the_one_that_was_rejected() -> None:
    """The LAST object, and this is not hypothetical here.

    `run_review_group` self-corrects once, so a reply can carry the rejected
    answer followed by the corrected one. Taking the first would act on the answer
    the validator already refused — the run would pay for a correction and then
    discard it.
    """
    rejected = _reply(_item(comment="first attempt"))
    corrected = _reply(_item(comment="second attempt, after the correction"))

    read = read_reply(f"{rejected}\n\nLet me redo that.\n\n{corrected}")

    assert isinstance(read, ReadReply)
    assert read.findings[0].comment == "second attempt, after the correction"


def test_an_object_without_the_key_is_unreadable() -> None:
    """Valid JSON, wrong contract. The reader must not fall back to "whatever
    array is in there" — a model that answered under `issues` or `comments` has
    answered a different question, and guessing which array it meant is how a
    review starts reporting the model's scratch notes."""
    read = read_reply(json.dumps({"issues": [_item()]}))

    assert isinstance(read, UnreadableReply)


def test_the_key_comes_from_the_shared_contract() -> None:
    """Not a literal in this module.

    The activity writes the key into the prompt and validates the reply against
    it; this reads the array back out. Two literals agree until one is edited, and
    the failure is silent: the reply is well-formed and the reader finds nothing.
    """
    import review_service.domain.reply as module

    source = (module.__file__ or "")
    assert source, "the module has no file to read"
    with open(source, encoding="utf-8") as handle:  # noqa: PTH123 - reading own source
        text = handle.read()
    assert "REVIEW_FINDINGS_KEY" in text
    assert '"findings"' not in text, (
        "the findings key is spelled literally here as well as in the contract; "
        "the two agree until one is edited"
    )


def test_unreadable_items_inside_a_readable_reply_are_still_counted() -> None:
    """The two levels do not replace each other.

    A reply in the right shape whose ITEMS are malformed is readable — and the
    per-item counters are what say so. A whole-reply reader that swallowed those
    would lose the distinction it was written to protect, one level down.
    """
    read = read_reply(_reply(_item(), {"nonsense": True}))

    assert isinstance(read, ReadReply)
    assert len(read.findings) == 1
    assert sum(read.dropped.values()) == 1
