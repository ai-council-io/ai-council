"""The two halves of one contract, checked against each other rather than apart.

The activity builds the prompt; review-service reads the reply. Nothing in either
service can see the other, and both had green tests while they disagreed: the
prompt asked for `file`/`quote`, the reader required `file_path`/`fragment`, and
every finding a model produced would have been dropped as "the item named no
file". The run would then have reported a CLEAN REVIEW — the strongest claim this
system makes, over a reply whose every item was thrown away.

## The gate reads what the MODEL sees, not what the module says

`build_review_prompt` is EXECUTED and its output is the subject. Reading the
module's source instead would pass on a prompt whose keys live in a docstring, a
comment, or a dead constant — a gate that checks the author knows rather than
checking what the reader is told. (AF-257 is that mistake made once already, with
an operator-facing `log` line deleted while the same words survived in a comment
three lines up.)

## And it round-trips, because agreeing on names is not agreeing

Naming the same keys proves the two sides SPELL the contract alike. It does not
prove a reply in that shape survives the reader — the ceiling, the severity
vocabulary, and the per-item drops all sit behind it. So the last test builds a
reply from the prompt's own example and requires a finding out the far end.
"""

from __future__ import annotations

import dataclasses
import json
import re
from typing import cast

import pytest
from agent_job_worker.activities.review import build_review_prompt
from ai_council_shared.agent_job_contract import (
    REVIEW_DEMANDED_FIELDS,
    REVIEW_EXAMINED_FIELDS,
    REVIEW_EXAMINED_KEY,
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    REVIEW_REQUIRED_FIELDS,
    ReviewGroupInput,
    ReviewUnitInput,
    ReviewVerdict,
)
from review_service.domain.reply import ReadReply, read_reply

_GROUP = ReviewGroupInput(
    anchor="src/api",
    units=[ReviewUnitInput(
        path="src/api/routes.py", operation="modified",
        hunks="@@ -1,2 +1,3 @@\n+cursor.execute(sql)\n",
    )],
    rules=["a gateway may not reach the database directly"],
    language="en",
)


#: What the group is judged on. Passed in rather than read off the units, because
#: the material is now resolved ONCE by the activity — on the branch road it is not
#: in the units at all — and this file's subject is the prompt, not that resolution.
_MATERIAL = f"--- {_GROUP.units[0].path} ---\n{_GROUP.units[0].hunks}"


def _prompt() -> str:
    return build_review_prompt(_GROUP, material=_MATERIAL)


def _example_object(prompt: str) -> dict[str, object]:
    """The JSON shape the prompt shows the model, parsed out of the prompt itself.

    Derived rather than restated: a gate that carried its own copy of the example
    would be a third spelling of the contract, and the third one drifts too.
    """
    match = re.search(r"\{\s*\"" + REVIEW_FINDINGS_KEY + r"\".*?\}\s*\]\s*\}", prompt,
                      re.DOTALL)
    assert match, "the prompt shows no findings object at all"
    parsed: object = json.loads(match.group(0))
    assert isinstance(parsed, dict), "the prompt's example is not a JSON object"
    return cast("dict[str, object]", parsed)


def _example_item(prompt: str) -> dict[str, object]:
    """The one finding inside the example, narrowed at the single place that reads it.

    `json.loads` yields `object` by construction, so every caller would otherwise
    repeat the same two isinstance checks — and the copy that forgot one would be an
    unchecked subscript that pyright names and no test does. Measured: it named
    three, in this file, while ruff and pytest were both green.
    """
    items = _example_object(prompt)[REVIEW_FINDINGS_KEY]
    assert isinstance(items, list), "the example's findings value is not an array"
    assert len(items) == 1, "the example shows no single finding to read keys off"
    item: object = items[0]
    assert isinstance(item, dict), "the example's finding is not an object"
    return cast("dict[str, object]", item)


def test_the_prompt_shows_the_shape_under_the_contract_s_key() -> None:
    assert REVIEW_FINDINGS_KEY in _example_object(_prompt())
    assert _example_item(_prompt()), "the example's finding carries no fields"


def test_every_field_the_reader_requires_is_asked_for_by_name() -> None:
    """The discriminating assertion, and the defect it was written from.

    A field the reader requires and the prompt never mentions is a field the model
    has no reason to send — so the item is dropped, silently, and the reply still
    parses as a review that raised nothing.
    """
    item = _example_item(_prompt())

    missing = [name for name in REVIEW_REQUIRED_FIELDS if name not in item]
    assert not missing, (
        f"the reader drops any item lacking {missing}, and the prompt never asks "
        f"for them — every finding would be discarded and the run would report a "
        f"clean review"
    )
    # The schema demands more than the reader requires (the title), and a field the
    # model learns about only from the CLI's refusal costs a correction per reply.
    unshown = [name for name in REVIEW_DEMANDED_FIELDS if name not in item]
    assert not unshown, (
        f"the schema demands {unshown} and the prompt's example never shows it — the "
        f"model meets it first as a refusal"
    )


def test_the_prompt_asks_for_no_field_the_reader_ignores() -> None:
    """The other direction, which is cheap and not free.

    A key in the example that the reader never reads is spent tokens and a
    promise: the model fills it, and nothing downstream can ever show it. Not an
    error, but it must be a decision — so the gate names it.
    """
    item = _example_item(_prompt())

    unread = set(item) - set(REVIEW_FINDING_FIELDS.values())
    assert not unread, (
        f"the prompt asks the model for {sorted(unread)}, which the reader never "
        f"reads — either read them or stop asking"
    )


def test_the_prompt_never_spells_a_key_the_contract_does_not_hold() -> None:
    """The prose around the example names fields too (`quote` MUST be verbatim…),
    and those sentences are what the model actually obeys. A backtick-quoted name
    that is not in the map is a second spelling in the one place nobody greps."""
    named = set(re.findall(r"`([a-z_]+)`", _prompt()))
    # The contract's WHOLE vocabulary, read off its own maps: both arrays' keys, both
    # item shapes, and the verdicts a declaration may carry.
    wire = (
        set(REVIEW_FINDING_FIELDS.values()) | set(REVIEW_EXAMINED_FIELDS.values())
        | {REVIEW_FINDINGS_KEY, REVIEW_EXAMINED_KEY}
        | {member.value for member in ReviewVerdict}
    )

    assert named, "the prompt names no field in prose — this gate reads the wrong shape"
    assert named <= wire, (
        f"the prompt's prose names {sorted(named - wire)}, which the contract does "
        f"not carry"
    )


def test_a_reply_built_from_the_prompt_s_own_example_survives_the_reader() -> None:
    """Round trip, because agreeing on names is not the same as agreeing.

    The severity vocabulary is shared with analyzer findings, the ceiling cuts at
    three, and every item passes four required-field checks. Filling the prompt's
    own example and reading it back is the one input that exercises all of them
    together.
    """
    item = _example_item(_prompt())

    filled = {
        REVIEW_FINDING_FIELDS["title"]: "Gateway queries the database directly",
        REVIEW_FINDING_FIELDS["file_path"]: "src/api/routes.py",
        REVIEW_FINDING_FIELDS["fragment"]: "cursor.execute(sql)",
        REVIEW_FINDING_FIELDS["comment"]: "the gateway reaches the database",
        REVIEW_FINDING_FIELDS["category"]: "layering",
        REVIEW_FINDING_FIELDS["rule"]: "a gateway may not reach the database directly",
        REVIEW_FINDING_FIELDS["severity"]: "high",
    }
    assert set(filled) == set(item), (
        "the example's keys and the round-trip's keys have diverged; this test "
        "would then prove nothing about the shape the model is shown"
    )

    read = read_reply(json.dumps({REVIEW_FINDINGS_KEY: [filled]}))

    assert isinstance(read, ReadReply), "a reply in the prompt's own shape was unreadable"
    assert read.dropped == {}, f"the reader dropped its own contract's item: {read.dropped}"
    assert len(read.findings) == 1
    assert read.findings[0].file_path == "src/api/routes.py"
    assert read.findings[0].fragment == "cursor.execute(sql)"
    assert read.findings[0].title == "Gateway queries the database directly"
    # The rule's name as the reviewer copied it; the run reads it against the call's rules.
    assert read.findings[0].rule_named == "a gateway may not reach the database directly"


def test_a_declaration_built_from_the_prompt_s_own_example_survives_the_reader() -> None:
    """The same round trip for the per-file verdicts: the example the model is shown,
    filled in, must come back as a declaration for the file it names — or every unit
    fails as "no verdict" while the model did exactly what it was asked."""
    example = _example_object(_prompt())[REVIEW_EXAMINED_KEY]
    assert isinstance(example, list) and len(example) == 1, (
        "the prompt shows no single declaration to read keys off"
    )
    declaration = example[0]
    assert isinstance(declaration, dict)
    assert set(declaration) == set(REVIEW_EXAMINED_FIELDS.values()), (
        "the example's declaration and the contract's map have diverged"
    )

    filled = {**declaration, REVIEW_EXAMINED_FIELDS["file_path"]: "src/api/routes.py"}
    read = read_reply(json.dumps({REVIEW_FINDINGS_KEY: [], REVIEW_EXAMINED_KEY: [filled]}))

    assert isinstance(read, ReadReply) and read.declarations is not None
    assert read.declarations.undeclared(["src/api/routes.py"]) == (), (
        "a declaration in the prompt's own shape did not declare its file"
    )


# --- the text SENT and the text SIGNED are one object ------------------------


@pytest.mark.parametrize("sighted", [False, True], ids=["blind", "sighted"])
def test_the_instruction_the_model_reads_is_the_one_the_fingerprint_signs(
    sighted: bool,
) -> None:
    """The seam neither service could see, and the type's own docstring predicted it.

    `ReviewerIdentity` folds the prompt by VALUE because the prompt IS what
    reaches the model, and its docstring names what the alternative costs: AF-221,
    where a cap sat outside the identity, changing it moved no hash, and nothing
    ever looked stale. Until 2026-09-02 that was reproduced here one service over
    — the host activity declared the instruction, the fingerprint signed whatever
    string a caller passed, and NOTHING in production built a `ReviewerIdentity`
    at all.

    **Both postures, and the sighted one is why.** Until 2026-09-22 this test read
    `REVIEW_INSTRUCTION in prompt` — true of BOTH prompts, because the blind text is
    a prefix of the sighted one — while the signature took the blind text on every
    road. The half of the prompt that promised a checkout moved no fingerprint, and
    the verdicts a reviewer stored while (unknown to everyone) standing in an empty
    directory could not be made stale by anything. So the WHOLE instruction the
    executed prompt opens with must equal what is signed, per posture.
    """
    from review_service.runner import reviewer_for

    group = (
        dataclasses.replace(
            _GROUP,
            material_segments=["p", "r"],
            checkout_segments=["p", "r", "run"],
            base_sha="a" * 40,
            head_sha="b" * 40,
        )
        if sighted else _GROUP
    )
    prompt = build_review_prompt(group, material=_MATERIAL)
    instruction, found, _ = prompt.partition("\n\nDirectory under review:")
    assert found, "the prompt no longer opens with the instruction and then the directory"

    signed = reviewer_for("claude-sonnet-5", language=group.language, in_tree=sighted)
    assert instruction == signed.prompt_text, (
        "the model is given one instruction and its verdicts are signed with another"
    )
    other_posture = reviewer_for(
        "claude-sonnet-5", language=group.language, in_tree=not sighted,
    )
    assert instruction != other_posture.prompt_text


def test_a_sighted_and_a_blind_reviewer_are_different_reviewers() -> None:
    from review_service.runner import reviewer_for

    assert (
        reviewer_for("claude-opus-5", language="en", in_tree=True).identity()
        != reviewer_for("claude-opus-5", language="en", in_tree=False).identity()
    ), "a verdict taken without the tree would be reused for a reviewer that had it"


def test_a_reviewer_writing_in_another_language_is_another_reviewer() -> None:
    """ADR-165: a finding written in Russian must not be reused for a project that
    now reads German — the language is part of the instruction, and the instruction
    is part of who reviewed."""
    from review_service.runner import reviewer_for

    assert (
        reviewer_for("claude-sonnet-5", language="ru", in_tree=True).identity()
        != reviewer_for("claude-sonnet-5", language="de", in_tree=True).identity()
    )


def test_the_instruction_cannot_be_overridden_per_installation() -> None:
    """ADR-080, enforced by REACHABILITY rather than by a rule.

    A value inside a content hash that a stand can edit gives two installations
    different identities for one unit, and neither can see that the other
    disagrees. So the instruction is a module constant with no settings field
    behind it — there is nowhere to override it from, which is stronger than a
    sentence saying not to.
    """
    from agent_job_worker import config as worker_config
    from review_service import config as review_config

    for settings in (worker_config.settings, review_config.settings):
        fields = set(type(settings).model_fields)
        prompt_fields = {f for f in fields if "prompt" in f or "instruction" in f}
        assert not prompt_fields, (
            f"{type(settings).__name__} exposes {prompt_fields}: a prompt a stand "
            f"can edit sits inside a content hash, and two stands then hold "
            f"different identities for one unit with nothing reporting it"
        )


def test_the_model_is_part_of_who_reviewed() -> None:
    """A different model IS a different reviewer, so reusing its verdict would be
    reusing somebody else's answer. Unlike the prompt, the model is legitimately
    a choice — each project's (ADR-165) — and two projects reviewed by different
    models SHOULD disagree about a unit's identity, which is the opposite of
    ADR-080's case."""
    from review_service.runner import reviewer_for

    assert (
        reviewer_for("claude-sonnet-5", language="en", in_tree=True).identity()
        != reviewer_for("qwen3.8-max", language="en", in_tree=True).identity()
    )

    with pytest.raises(ValueError, match="must name the model"):
        reviewer_for("  ", language="en", in_tree=True)
