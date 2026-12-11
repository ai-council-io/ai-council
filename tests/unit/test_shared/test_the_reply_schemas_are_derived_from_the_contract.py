"""The JSON Schemas a reviewer and a second-pass judge are held to come from the contract.

`claude -p --json-schema` makes the CLI deliver a schema-valid object in the run's
`result.structured_output`, whatever the model wrote around it — measured on 2.1.280
in the reviewer's own posture, with a prompt that asked for prose first: the model
wrote two paragraphs, read a file, and then called the CLI's `StructuredOutput` tool
with the object. That closes the class the live runs kept hitting (a correct review
reported in prose, `knowledge/decision/9f9aad32…`) by mechanism rather than by
wording.

A schema written by hand would be the third spelling of the reply's shape, beside the
prompt's example (`_SHAPE`) and the reader (`review_service.domain.reply`), and the
first pair already drifted once — every finding dropped as "named no file" while both
sides' tests were green. So the schema is DERIVED from the same field map, and these
tests read it off the map rather than restating it.
"""

from __future__ import annotations

import jsonschema
from ai_council_shared.agent_job_contract import (
    REVIEW_DEMANDED_FIELDS,
    REVIEW_EXAMINED_FIELDS,
    REVIEW_EXAMINED_KEY,
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    REVIEW_REQUIRED_FIELDS,
    SECOND_PASS_FIELDS,
    SECOND_PASS_REFUTED_KEY,
    SECOND_PASS_REQUIRED_FIELDS,
    ReviewVerdict,
    review_output_schema,
    second_pass_output_schema,
)
from ai_council_shared.severity import Severity


def _items(schema: dict, key: str) -> dict:
    assert schema["type"] == "object"
    assert key in schema["required"], f"the object must carry its {key!r} array"
    array = schema["properties"][key]
    assert array["type"] == "array"
    return array["items"]


def test_a_review_answer_must_carry_both_of_its_arrays() -> None:
    """The findings AND the per-file verdicts. An object without the second is an
    answer that vouches for nothing it was given — the shape a reviewer with nothing
    to judge produced live (`{"findings": []}`, no words), which read as clean."""
    assert review_output_schema()["required"] == [REVIEW_FINDINGS_KEY, REVIEW_EXAMINED_KEY]


_FILE = REVIEW_EXAMINED_FIELDS["file_path"]
_VERDICT = REVIEW_EXAMINED_FIELDS["verdict"]
_REASON = REVIEW_EXAMINED_FIELDS["reason"]


def _accepts(entry: dict[str, str]) -> bool:
    """Whether the review schema admits an answer declaring this one entry.

    Asked of a JSON Schema validator rather than read off the schema's structure: what
    matters is what the CLI will refuse, and the structure that expresses a conditional
    requirement (`anyOf`, `if`/`then`) is the implementation's to choose.
    """
    answer = {REVIEW_FINDINGS_KEY: [], REVIEW_EXAMINED_KEY: [entry]}
    return jsonschema.Draft202012Validator(review_output_schema()).is_valid(answer)


def test_a_verdict_names_its_file_and_one_of_the_two_outcomes() -> None:
    reviewed = ReviewVerdict.REVIEWED.value

    assert _accepts({_FILE: "a.py", _VERDICT: reviewed}), (
        "the positive control: a plain `reviewed` must pass, or every refusal below "
        "is the schema refusing everything"
    )
    assert not _accepts({_VERDICT: reviewed}), "a verdict must name its file"
    assert not _accepts({_FILE: "a.py"}), "a file must carry a verdict"
    assert not _accepts({_FILE: "a.py", _VERDICT: "looked at it"}), (
        "a verdict the reader does not know would read as no verdict at all"
    )
    assert not _accepts({_FILE: "a.py", _VERDICT: reviewed, "note": "x"}), (
        "a key the reader ignores is a place for the answer to go and be lost"
    )


def test_a_verdict_that_does_not_vouch_must_say_why() -> None:
    """Measured live (measurement 10, 2026-09-23): the schema asked for `file` and
    `verdict` only, so a `could_not_review` could arrive without its cause and reach the
    run's coverage as "it gave no reason" — the one refusal that lands in front of a
    person, left to prose to enforce.

    The CLI does enforce the condition: the same prompt ("could_not_review, and do NOT
    include a reason") against the lax schema came back without a reason in 2 turns,
    and against this one with a reason in 3, the first attempt refused by the CLI; an
    EMPTY reason was refused the same way (`scratchpad/schema-anyof`).
    """
    for verdict in ReviewVerdict:
        bare = {_FILE: "a.py", _VERDICT: verdict.value}
        empty = {**bare, _REASON: ""}
        said = {**bare, _REASON: "the checkout holds no such file"}

        assert _accepts(said), f"{verdict.value} with a reason must pass"
        assert _accepts(bare) is verdict.vouches, (
            f"{verdict.value}: a verdict that does not vouch for its file must say why, "
            "and one that does may"
        )
        assert _accepts(empty) is verdict.vouches, (
            f"{verdict.value}: an empty reason is no reason"
        )
    assert any(not verdict.vouches for verdict in ReviewVerdict), (
        "no verdict refuses to vouch, so the loop above asserted nothing about a reason"
    )


def test_the_review_schema_names_every_field_the_reader_reads() -> None:
    items = _items(review_output_schema(), REVIEW_FINDINGS_KEY)

    assert set(items["properties"]) == set(REVIEW_FINDING_FIELDS.values()), (
        "the schema and the field map disagree about what a finding carries — a field "
        "the reader reads but the schema forbids is a field no reply can ever contain"
    )
    assert items["required"] == list(REVIEW_DEMANDED_FIELDS)
    assert set(REVIEW_REQUIRED_FIELDS) <= set(REVIEW_DEMANDED_FIELDS), (
        "the reader drops an item lacking a field the schema never demanded — the CLI "
        "would accept a reply whose every finding is then thrown away"
    )


def _finding_accepted(item: dict[str, str]) -> bool:
    """Whether the review schema admits an answer carrying this one finding."""
    answer = {REVIEW_FINDINGS_KEY: [item], REVIEW_EXAMINED_KEY: []}
    return jsonschema.Draft202012Validator(review_output_schema()).is_valid(answer)


def test_a_finding_is_named_by_the_model_that_raised_it() -> None:
    """The title is what a person reads first, so the CLI makes the model write one.

    Demanded by the SCHEMA and not by the reader, on purpose: the CLI refuses a reply
    without it and the model tries again, which costs a turn; the reader dropping a
    finding over its missing name would cost the finding. A problem without a name is
    still a problem.
    """
    title = REVIEW_FINDING_FIELDS["title"]
    named = {
        REVIEW_FINDING_FIELDS["file_path"]: "a.py",
        REVIEW_FINDING_FIELDS["fragment"]: "x = 1",
        REVIEW_FINDING_FIELDS["comment"]: "x is never read",
        REVIEW_FINDING_FIELDS["severity"]: "low",
        title: "Unused assignment",
    }
    nameless = {k: v for k, v in named.items() if k != title}

    assert _finding_accepted(named), (
        "the positive control: a named finding must pass, or every refusal below is "
        "the schema refusing everything"
    )
    assert not _finding_accepted(nameless), "the CLI would accept a finding with no name"
    assert not _finding_accepted({**named, title: ""}), "an empty name is no name"
    assert title in REVIEW_DEMANDED_FIELDS
    assert title not in REVIEW_REQUIRED_FIELDS, (
        "the reader would drop a real finding over its missing name"
    )


def test_the_review_schema_grades_on_the_one_severity_scale() -> None:
    items = _items(review_output_schema(), REVIEW_FINDINGS_KEY)
    severity = items["properties"][REVIEW_FINDING_FIELDS["severity"]]

    assert severity["enum"] == [member.value for member in Severity], (
        "a severity the scale does not know is read as ABSENT by the reader, so a "
        "schema allowing one would let a graded finding arrive ungraded"
    )


def test_the_second_pass_schema_names_the_refutation_fields() -> None:
    items = _items(second_pass_output_schema(), SECOND_PASS_REFUTED_KEY)

    assert set(items["properties"]) == set(SECOND_PASS_FIELDS.values())
    assert items["required"] == list(SECOND_PASS_REQUIRED_FIELDS)
    assert items["properties"][SECOND_PASS_FIELDS["index"]]["type"] == "integer", (
        "the finding a refutation removes is named by its printed number"
    )


def test_neither_schema_admits_keys_nobody_reads() -> None:
    """A key the reader ignores is a place for the answer to go and be lost. The
    per-file verdicts are held to the same by `test_a_verdict_names_its_file_and_one_of_
    the_two_outcomes`, which asks a validator rather than reading the structure."""
    for schema, key in (
        (review_output_schema(), REVIEW_FINDINGS_KEY),
        (second_pass_output_schema(), SECOND_PASS_REFUTED_KEY),
    ):
        assert schema["additionalProperties"] is False
        assert _items(schema, key)["additionalProperties"] is False
