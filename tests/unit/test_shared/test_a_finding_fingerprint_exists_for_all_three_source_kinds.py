"""Does a stored judgement still apply to THIS finding? (block B5)

A finding has two identities, exactly as a review unit does, and for the same
reason — one alone is wrong in each direction::

    identity     the FQN, content-free    survives an edit above it in the file
    fingerprint  WITH content             decides whether a stored verdict still applies

The fingerprint is built for ALL THREE source kinds at once, because the project
solves the general problem rather than the case in front of it. Review is the
first CONSUMER that cannot work without it, not its owner.

Two of the three inputs already exist and were simply never read::

    native     the smell's FQN is derived from content — already a content key
    external   SonarQube ships a per-line `hash` and nothing consumed it
    model      nothing arrives; the quoted fragment is the content

The external case carries a measured nuance rather than a guess. Counted on this
deployment 2026-09-01::

    located, hash present   4706
    located, NO hash           3   file-level rules (php:S113) — no line, no line hash
    line present, no hash      0   the only position-dependent cell, and it is EMPTY

So a file-level finding is not an incomplete one: its content IS rule plus file,
and it is perfectly stable. A finding that HAS a line and no hash is the shape
that would be position-dependent — nonexistent today, and refused rather than
invented, because guessing there means a verdict silently follows a moved line.
"""

from __future__ import annotations

import pytest
from ai_council_shared.finding_identity import (
    SourceKind,
    finding_fingerprint,
)

_NATIVE_RULE = "god_component"
_NATIVE_FQN = "smell/god_component:pkg/api"


# --- one function, three kinds ------------------------------------------------


def test_a_native_finding_signs_with_its_content_derived_fqn() -> None:
    got = finding_fingerprint(
        kind=SourceKind.NATIVE, rule=_NATIVE_RULE, content_fqn=_NATIVE_FQN)
    assert got.value
    assert got.unusable_reason == ""


def test_an_external_finding_signs_with_the_line_hash_it_already_ships() -> None:
    """The source solved the hard half — matching a finding to the same finding
    after the code moved — and we were not taking the answer."""
    got = finding_fingerprint(
        kind=SourceKind.EXTERNAL, rule="python:S3776",
        file_path="api/main.py", line_hash="d41d8cd98f00b204")
    assert got.value
    assert got.unusable_reason == ""


def test_a_model_finding_signs_with_the_fragment_it_quoted() -> None:
    got = finding_fingerprint(
        kind=SourceKind.MODEL, rule="convention/no-smart-gateway",
        fragment="return db.query('select 1')")
    assert got.value
    assert got.unusable_reason == ""


def test_every_kind_is_answered() -> None:
    """The positive control. A function handling two kinds and returning a blank
    for the third would satisfy each test above read alone, and the blank would
    then compare equal to another blank — two DIFFERENT unknowns signing alike."""
    answered = {
        SourceKind.NATIVE: finding_fingerprint(
        kind=SourceKind.NATIVE, rule=_NATIVE_RULE, content_fqn=_NATIVE_FQN),
        SourceKind.EXTERNAL: finding_fingerprint(
            kind=SourceKind.EXTERNAL, rule="r", file_path="a.py", line_hash="h"),
        SourceKind.MODEL: finding_fingerprint(
            kind=SourceKind.MODEL, rule="r", fragment="code"),
    }
    assert len(answered) == len(list(SourceKind))
    assert all(f.value for f in answered.values())
    assert len({f.value for f in answered.values()}) == 3


# --- content moves, the fingerprint moves -------------------------------------


def test_a_changed_line_hash_stales_the_finding() -> None:
    """The discriminating input for the whole mechanism: same rule, same file,
    different content."""
    before = finding_fingerprint(
        kind=SourceKind.EXTERNAL, rule="r", file_path="a.py", line_hash="one")
    after = finding_fingerprint(
        kind=SourceKind.EXTERNAL, rule="r", file_path="a.py", line_hash="two")
    assert before.value != after.value


def test_a_changed_fragment_stales_a_model_finding() -> None:
    before = finding_fingerprint(kind=SourceKind.MODEL, rule="r", fragment="a")
    after = finding_fingerprint(kind=SourceKind.MODEL, rule="r", fragment="b")
    assert before.value != after.value


def test_the_rule_is_part_of_every_kind() -> None:
    """Two different rules firing on the same line are two findings, and a stored
    verdict for one must not be reused for the other."""
    one = finding_fingerprint(
        kind=SourceKind.EXTERNAL, rule="one", file_path="a.py", line_hash="h")
    two = finding_fingerprint(
        kind=SourceKind.EXTERNAL, rule="two", file_path="a.py", line_hash="h")
    assert one.value != two.value


def test_the_kind_is_part_of_the_fingerprint() -> None:
    """A model finding and an analyzer finding that share a rule name are not the
    same finding, and their verdicts are not interchangeable.

    The inputs are chosen so that the EVIDENCE reads identically ("x" for both):
    with a padded fixed tuple the field positions separated the kinds by
    accident, the kind itself carried nothing, and dropping it changed no answer
    at all — measured by mutation. Equal evidence is the input on which the
    dropped kind answers wrongly.
    """
    model = finding_fingerprint(kind=SourceKind.MODEL, rule="r", fragment="x")
    native = finding_fingerprint(kind=SourceKind.NATIVE, rule="r", content_fqn="x")
    assert model.value != native.value


def test_the_same_inputs_agree_across_runs() -> None:
    args = {"kind": SourceKind.MODEL, "rule": "r", "fragment": "code"}
    assert finding_fingerprint(**args).value == finding_fingerprint(**args).value


# --- the measured external nuance ---------------------------------------------


def test_a_file_level_external_finding_is_stable_without_a_line_hash() -> None:
    """Measured, not assumed: 3 of 4709 external findings have no line and no
    line hash — file-level rules whose place IS the file. Refusing them would
    call three perfectly stable findings unmatchable."""
    got = finding_fingerprint(
        kind=SourceKind.EXTERNAL, rule="php:S113", file_path="src/x.php")
    assert got.value
    assert got.unusable_reason == ""


def test_a_located_external_finding_without_a_hash_is_refused() -> None:
    """The empty cell of the measurement, and the only position-dependent one.

    A finding that has a line but no hash could only be matched by its position,
    and an edit above it moves that position while the finding stays the same.
    Signing it anyway makes a verdict follow a line rather than a defect. Zero
    such rows exist today; if a source ever produces one, it refuses.
    """
    got = finding_fingerprint(
        kind=SourceKind.EXTERNAL, rule="r", file_path="a.py", line=42)
    assert got.value == ""
    assert "line" in got.unusable_reason


def test_the_line_number_never_enters_a_fingerprint() -> None:
    """An edit above a finding moves its line and leaves the finding alone."""
    without = finding_fingerprint(
        kind=SourceKind.EXTERNAL, rule="r", file_path="a.py", line_hash="h")
    with_line = finding_fingerprint(
        kind=SourceKind.EXTERNAL, rule="r", file_path="a.py", line_hash="h", line=99)
    assert without.value == with_line.value


# --- refusal is never a value -------------------------------------------------


@pytest.mark.parametrize(
    ("label", "kwargs", "word"),
    [
        ("native with no content key",
         {"kind": SourceKind.NATIVE, "rule": "r"}, "content"),
        ("model with no fragment",
         {"kind": SourceKind.MODEL, "rule": "r"}, "fragment"),
        ("external with no file",
         {"kind": SourceKind.EXTERNAL, "rule": "r", "line_hash": "h"}, "file"),
        ("no rule at all",
         {"kind": SourceKind.MODEL, "rule": "", "fragment": "x"}, "rule"),
    ],
)
def test_an_unresolved_input_refuses_rather_than_hashing_a_blank(
    label: str, kwargs: dict[str, object], word: str,
) -> None:
    """Hashing an unknown as an empty string makes two DIFFERENT unknowns sign
    identically — and a matching signature reads as "already judged"."""
    got = finding_fingerprint(**kwargs)  # type: ignore[arg-type]
    assert got.value == "", label
    assert word in got.unusable_reason, label


def test_a_refusal_never_carries_a_value() -> None:
    refused = finding_fingerprint(kind=SourceKind.MODEL, rule="r")
    assert refused.unusable_reason, "this input must refuse, or the test below is vacuous"
    assert refused.value == ""
