"""A reviewer says, per file it was given, whether it judged it — or that it could not.

Under `--json-schema` the answer is always an OBJECT, and an object whose findings
array is empty is the strongest claim this system makes: "checked, nothing wrong".
Measured 2026-09-23 on the real worker path (`build_review_prompt`, `run_agent`, the
review schema, the review validator, `REGENERATE`): a reviewer given nothing it could
judge — no diff, an empty working directory — answered `{"findings": []}` with not one
word. The validator accepted it, no correction ran, and the group would have been
stored as a clean review. The word detector had nothing to read, and the text validator
before the schema would have accepted the same answer: the model wrote the JSON as text.

The old shape gave a model no way to say "I could not". `examined` does, per file, and
the ABSENCE of a verdict for a file is itself a refusal to vouch for it. One reader of
that declaration lives in the contract and both halves call it: the host worker, to ask
for one correction when a file went undeclared, and review-service, to record the units.
"""

from __future__ import annotations

import pytest
from ai_council_shared.agent_job_contract import (
    REVIEW_EXAMINED_FIELDS,
    ReviewVerdict,
    read_declarations,
)

_FILE = REVIEW_EXAMINED_FIELDS["file_path"]
_VERDICT = REVIEW_EXAMINED_FIELDS["verdict"]
_REASON = REVIEW_EXAMINED_FIELDS["reason"]


def _entry(path: str, verdict: str, reason: str = "") -> dict[str, str]:
    return {_FILE: path, _VERDICT: verdict, _REASON: reason}


def test_every_file_judged_leaves_nothing_undeclared() -> None:
    declared = read_declarations([
        _entry("api/gateway.py", ReviewVerdict.REVIEWED),
        _entry("api/routes.py", ReviewVerdict.REVIEWED),
    ])

    assert declared.undeclared(["api/gateway.py", "api/routes.py"]) == ()
    assert declared.could_not == {}
    # The positive control for every `not in declared.reviewed` below: without it an
    # implementation that never vouches for anything would pass those as well.
    assert declared.reviewed == frozenset({"api/gateway.py", "api/routes.py"})


def test_a_file_the_reviewer_never_named_is_undeclared() -> None:
    """The discriminating input: one of two files silently left out. A reader that
    counted entries instead of matching paths would call this complete."""
    declared = read_declarations([_entry("api/gateway.py", ReviewVerdict.REVIEWED)])

    assert declared.undeclared(["api/gateway.py", "api/routes.py"]) == ("api/routes.py",)


def test_could_not_review_is_a_declaration_with_its_reason() -> None:
    """Saying "I could not" IS an answer — honest, and the unit it names becomes a
    failed unit with the reviewer's own reason, not a clean one."""
    declared = read_declarations([
        _entry("api/gateway.py", ReviewVerdict.COULD_NOT_REVIEW, "the diff is empty"),
    ])

    assert declared.undeclared(["api/gateway.py"]) == ()
    assert declared.could_not == {"api/gateway.py": "the diff is empty"}
    assert "api/gateway.py" not in declared.reviewed


def test_a_path_written_relative_to_the_tree_still_counts() -> None:
    """The reviewer stands in the checkout, and `./api/gateway.py` is the same file.
    Refusing it would spend a correction on spelling."""
    declared = read_declarations([_entry("./api/gateway.py", ReviewVerdict.REVIEWED)])

    assert declared.undeclared(["api/gateway.py"]) == ()


@pytest.mark.parametrize("could_not_first", [False, True], ids=["reviewed-first", "could-not-first"])
def test_a_file_declared_both_ways_is_not_vouched_for(could_not_first: bool) -> None:
    """Two contradictory verdicts for one file. The conservative reading wins: a
    reviewer that ALSO said it could not judge the file has not vouched for it.

    Both orders, because the likeliest wrong reader — a loop that lets the last entry
    for a path win — agrees with the conservative one on exactly one of them."""
    entries = [
        _entry("api/gateway.py", ReviewVerdict.REVIEWED),
        _entry("api/gateway.py", ReviewVerdict.COULD_NOT_REVIEW, "ran out of time"),
    ]
    declared = read_declarations(entries[::-1] if could_not_first else entries)

    assert declared.could_not == {"api/gateway.py": "ran out of time"}
    assert "api/gateway.py" not in declared.reviewed


def test_an_entry_the_contract_does_not_describe_declares_nothing() -> None:
    """An unknown verdict, an entry with no file, or something that is not an entry
    at all: none of them is a verdict, so none of them vouches for a file. The schema
    forbids all three; a reader that trusted them would turn noise into "reviewed"."""
    declared = read_declarations([
        _entry("api/gateway.py", "looked at it"),
        {_VERDICT: ReviewVerdict.REVIEWED},
        "api/routes.py",
        None,
    ])

    assert declared.undeclared(["api/gateway.py", "api/routes.py"]) == (
        "api/gateway.py", "api/routes.py",
    )


def test_no_array_at_all_declares_nothing() -> None:
    for absent in (None, {}, "examined"):
        assert read_declarations(absent).undeclared(["a.py"]) == ("a.py",)
