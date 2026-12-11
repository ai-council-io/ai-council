"""Anchoring a model's quoted fragment to lines (block B4, stages 1 and 3).

The model does not name a line — it quotes code. The code derives the line from
the quote. That is the whole difference from the two places this project already
turns text into a position (`parse-precommit-output.ts`, `external_findings.py`):
there the TOOL prints the number, here nobody does.

Four stages in falling order of reliability; 1 and 3 need only the diff, so they
serve every source::

    1  match against the hunks of the file the finding claims
    2  search the whole file          — deferred, needs a tree
    3  search the hunks of every OTHER file in the run
    4  ask the model                  — last, and not built here

**A finding that could not be placed is a THIRD STATE.** Not dropped (that loses
a real finding) and not pinned to line 1 (that is a lie). It reaches the reader
marked "place not determined", with the CAUSE, and the count of such findings is
printed beside the count of placed ones. The causes mean different things::

    not in the diff at all      the finding is probably wrong
    in more than one file       template code; picking one swaps a wrong line
                                for a different wrong line
    only in removed lines       the finding is probably RIGHT and has no line
                                on the new side to point at
    the file was not supplied   the finding was never checked

The reason field exists from the first version deliberately: adding it later
means re-interpreting every past run that did not record one.
"""

from __future__ import annotations

from review_service.domain.anchoring import (
    Hunk,
    Unplaceable,
    anchor_fragment,
    placement_counts,
)

# `api/main.py` hunk: two context lines, one added, one removed.
MAIN = Hunk(
    file_path="api/main.py",
    new_start=10,
    lines=(
        " def handler():",
        "-    return legacy()",
        "+    return db.query('select 1')",
        "     return None",
    ),
)
VIEWS = Hunk(
    file_path="api/views.py",
    new_start=40,
    lines=(" class View:", "+    return db.query('select 1')"),
)


# --- stage 1: the file the finding claims ------------------------------------


def test_a_fragment_in_the_claimed_file_is_placed_there() -> None:
    anchor = anchor_fragment(
        "return db.query('select 1')", hunks=(MAIN,), claimed_file="api/main.py")
    assert anchor.place is not None
    assert (anchor.place.file_path, anchor.place.line) == ("api/main.py", 11)
    assert anchor.unplaceable is None


def test_the_claimed_file_wins_over_an_identical_fragment_elsewhere() -> None:
    """The discriminating input for the ORDER of the stages.

    An implementation that searches every file at once and takes the first match
    passes when the fragment is unique — and on template code, which is the case
    stage 3 exists for, it picks arbitrarily. Here the same line is in both
    files, and the claimed one must win.
    """
    anchor = anchor_fragment(
        "return db.query('select 1')", hunks=(VIEWS, MAIN), claimed_file="api/main.py")
    assert anchor.place is not None
    assert anchor.place.file_path == "api/main.py"


def test_indentation_and_diff_markers_are_normalised_away() -> None:
    """The model quotes code, not a diff. A fragment pasted with its original
    indentation, or with a leading `+`, is the same fragment."""
    for fragment in ("    return db.query('select 1')", "+    return db.query('select 1')"):
        anchor = anchor_fragment(fragment, hunks=(MAIN,), claimed_file="api/main.py")
        assert anchor.place is not None, fragment


def test_a_multi_line_fragment_is_placed_at_its_first_line() -> None:
    anchor = anchor_fragment(
        "def handler():\nreturn db.query('select 1')",
        hunks=(MAIN,), claimed_file="api/main.py")
    assert anchor.place is not None
    assert anchor.place.line == 10


# --- stage 3: the other files of the run --------------------------------------


def test_a_fragment_from_a_neighbour_is_relocated_to_its_real_home() -> None:
    """The case this stage exists for: the agent read a neighbouring file,
    described code from THERE, and filed the finding against the file it was
    checking."""
    anchor = anchor_fragment(
        "class View:", hunks=(MAIN, VIEWS), claimed_file="api/main.py")
    assert anchor.place is not None
    assert (anchor.place.file_path, anchor.place.line) == ("api/views.py", 40)


def test_two_homes_refuse_rather_than_choose() -> None:
    """Boilerplate legitimately appears in several files. Choosing swaps one
    wrong position for another, and the reader cannot tell that happened."""
    other = Hunk(file_path="api/other.py", new_start=5, lines=("+    return db.query('select 1')",))
    only_context = Hunk(file_path="api/main.py", new_start=1, lines=(" import os",))
    anchor = anchor_fragment(
        "return db.query('select 1')",
        hunks=(only_context, VIEWS, other), claimed_file="api/main.py")
    assert anchor.place is None
    assert anchor.unplaceable is Unplaceable.AMBIGUOUS


def test_a_missing_claimed_file_does_not_stop_the_search_of_the_others() -> None:
    """The ordering the first implementation got wrong, caught by its own test.

    "The file was not supplied" describes a finding NOBODY CHECKED. If stage 3
    then finds the fragment's real home, the finding WAS checked and relocating
    it is the better answer — so the missing-file cause is the fallback, never
    the short circuit.
    """
    relocated = anchor_fragment("class View:", hunks=(VIEWS,), claimed_file="api/gone.py")
    assert relocated.place is not None
    assert relocated.place.file_path == "api/views.py"


# --- the third state, and its causes ------------------------------------------


def test_a_fragment_nowhere_in_the_diff_is_unplaced_and_says_so() -> None:
    anchor = anchor_fragment("totally invented line", hunks=(MAIN,), claimed_file="api/main.py")
    assert anchor.place is None
    assert anchor.unplaceable is Unplaceable.NOT_IN_DIFF


def test_a_fragment_only_on_the_removed_side_gets_its_own_cause() -> None:
    """The discriminating pair against `NOT_IN_DIFF`, and they mean opposite
    things about the finding: "not in the diff" reads as "probably wrong", while
    a quote of a DELETED line is probably right and simply has no line on the new
    side to attach to. One shared cause would tell the reader the opposite of the
    truth about half of them.
    """
    anchor = anchor_fragment("return legacy()", hunks=(MAIN,), claimed_file="api/main.py")
    assert anchor.place is None
    assert anchor.unplaceable is Unplaceable.ONLY_REMOVED


def test_a_claimed_file_absent_from_the_run_is_a_different_cause_again() -> None:
    """"Not checked" is not "checked and not found"."""
    anchor = anchor_fragment(
        "anything", hunks=(MAIN,), claimed_file="api/never_supplied.py")
    assert anchor.unplaceable is Unplaceable.FILE_NOT_SUPPLIED


def test_every_cause_is_distinct() -> None:
    """The positive control for the four assertions above: an implementation
    returning one constant would satisfy each of them read alone."""
    assert len({c.value for c in Unplaceable}) == len(list(Unplaceable))


def test_an_unplaced_fragment_is_never_pinned_to_the_first_line() -> None:
    """The lie this state exists to refuse."""
    anchor = anchor_fragment("invented", hunks=(MAIN,), claimed_file="api/main.py")
    assert anchor.place is None


# --- what the report owes -----------------------------------------------------


def test_the_unplaced_are_counted_beside_the_placed() -> None:
    anchors = [
        anchor_fragment("return db.query('select 1')", hunks=(MAIN,), claimed_file="api/main.py"),
        anchor_fragment("invented", hunks=(MAIN,), claimed_file="api/main.py"),
        anchor_fragment("return legacy()", hunks=(MAIN,), claimed_file="api/main.py"),
    ]
    counts = placement_counts(anchors)
    assert (counts.placed, counts.unplaced) == (1, 2)
    assert counts.by_cause[Unplaceable.NOT_IN_DIFF] == 1
    assert counts.by_cause[Unplaceable.ONLY_REMOVED] == 1


def test_the_causes_are_reported_apart_not_summed() -> None:
    """A single "2 unplaced" hides that one finding is probably wrong and the
    other probably right — which is the entire reason the causes are named."""
    anchors = [
        anchor_fragment("invented", hunks=(MAIN,), claimed_file="api/main.py"),
        anchor_fragment("return legacy()", hunks=(MAIN,), claimed_file="api/main.py"),
    ]
    assert len(placement_counts(anchors).by_cause) == 2


def test_counting_nothing_reports_no_share() -> None:
    counts = placement_counts([])
    assert (counts.placed, counts.unplaced) == (0, 0)
    assert counts.placed_share is None
