"""A review finding is a judgement; WHERE to look is a separate thing.

The finding model was inherited from external sources — SonarQube-shaped: rule +
file + line. That is a LINTER's model, and review breaks it immediately::

    "these three modules reach the database around the repository"   many places
    "extract these functions into a new module"                      a file that
                                                                     does not exist
    "this MR does two unrelated things, split it"                    no place at all

The schema never required one file, and that was MEASURED before deciding
(2026-08-31, live Neo4j)::

    :Finding with a file_path        32516
    :Finding without one              650      <- architectural smells, already in prod
    of those, carrying edges          652 of 653

So the constraint was in the author's head, not in the graph. A finding carries
ZERO OR MORE places; a place carries a file and maybe a line; the judgement
carries neither.

A finding with no place says WHY by its cause (`Unplaceable`), never by the emptiness
of its places. It does not LOSE places: the place is a property of the stored finding,
and a finding whose file left the line's change goes with its verdict (ADR-171). The
model "the prune takes the place, the judgement survives" — once pinned here against
`without_place` — was never what storage did, and was removed with it.
"""

from __future__ import annotations

import dataclasses

import pytest
from review_service.domain.finding import (
    CommentForm,
    Place,
    ReviewFinding,
    comment_form,
)


def _finding(
    *places: Place, judgement: str = "reaches the database directly",
) -> ReviewFinding:
    return ReviewFinding(
        rule="convention/no-smart-gateway", judgement=judgement, places=tuple(places))


# --- the judgement has no path ----------------------------------------------


def test_a_finding_can_carry_no_place_at_all() -> None:
    """"This MR does two unrelated things" has no address, in principle.

    A model that demands one would force the author to invent a file, and the
    reader would then go and look at a file that has nothing to do with it.
    """
    finding = _finding(judgement="this change does two unrelated things")
    assert finding.places == ()
    assert finding.judgement


def test_the_judgement_itself_holds_no_path() -> None:
    """Structural, because the interesting failure is a future ADDITION — the
    linter shape is the one everybody reaches for."""
    fields = {f.name for f in dataclasses.fields(ReviewFinding)}
    assert "file_path" not in fields
    assert "line" not in fields
    assert "places" in fields


def test_one_finding_can_name_several_places() -> None:
    finding = _finding(
        Place(file_path="a/x.py", line=10),
        Place(file_path="b/y.py", line=3),
        Place(file_path="c/z.py"),
    )
    assert len(finding.places) == 3


# --- a place is a place, not a plan -----------------------------------------


def test_a_place_may_have_no_line() -> None:
    """An architectural finding is about a package or a module, not a line. The
    live graph already holds 650 such findings, so this is the shape the schema
    has carried all along."""
    assert Place(file_path="services/api").line is None


def test_a_place_needs_a_file() -> None:
    """"Where to look" with no file is not a place — it is an empty string
    pretending to be one, and a reader sent there learns nothing."""
    with pytest.raises(ValueError, match="file"):
        Place(file_path="   ")


def test_a_suggested_new_path_is_not_a_place() -> None:
    """"Extract these into `services/api/repo.py`" names a file that does not
    exist yet. A place is WHERE TO LOOK, not where something will be — putting
    the proposal in the address sends the reader to a 404 and loses the two
    files they should actually read."""
    finding = _finding(
        Place(file_path="services/api/main.py", line=40),
        Place(file_path="services/api/views.py", line=12),
        judgement="extract these into services/api/repo.py",
    )
    assert [p.file_path for p in finding.places] == [
        "services/api/main.py", "services/api/views.py"]
    assert "repo.py" in finding.judgement


# --- which comment form the forge gets --------------------------------------


def test_exactly_one_located_place_is_an_inline_comment() -> None:
    assert comment_form(_finding(Place(file_path="a.py", line=7))) is CommentForm.INLINE


def test_two_places_publish_once_as_a_general_comment() -> None:
    """The acceptance, stated as the thing that must not happen: a finding with
    two places is ONE judgement and must not be posted twice.

    Publishing per place would show the reader the same sentence in two files
    and hide that it is one problem spanning both — which is precisely what the
    multi-place form exists to express.
    """
    finding = _finding(Place(file_path="a.py", line=1), Place(file_path="b.py", line=2))
    assert comment_form(finding) is CommentForm.GENERAL


def test_no_place_publishes_as_a_general_comment() -> None:
    """Not dropped. The forge has two comment shapes; a finding with no address
    belongs in the second, and silence would lose the judgement entirely."""
    assert comment_form(_finding()) is CommentForm.GENERAL


def test_one_place_with_no_line_is_a_general_comment() -> None:
    """An inline comment needs a line to attach to. A place naming only a file
    is real and useful — it just cannot be anchored in the diff."""
    assert comment_form(_finding(Place(file_path="services/api"))) is CommentForm.GENERAL


def test_every_finding_gets_exactly_one_form() -> None:
    """The positive control: `comment_form` is total.

    Without this, an implementation returning `INLINE` for its one happy case
    and `None` elsewhere would satisfy the tests above by accident and drop
    findings at publication.
    """
    cases = [
        _finding(),
        _finding(Place(file_path="a.py")),
        _finding(Place(file_path="a.py", line=1)),
        _finding(Place(file_path="a.py", line=1), Place(file_path="b.py", line=2)),
        _finding(Place(file_path="a.py"), Place(file_path="b.py", line=2)),
    ]
    forms = [comment_form(f) for f in cases]
    assert all(isinstance(form, CommentForm) for form in forms)
    assert set(forms) == {CommentForm.INLINE, CommentForm.GENERAL}
