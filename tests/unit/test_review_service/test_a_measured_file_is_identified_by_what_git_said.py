"""The BRANCH road's answer to "what identifies the material of this unit".

Its sibling is `supplied_files`, and the two exist because the question has two
honest answers depending on who is asking. A caller that handed over the whole
diff knows its text and nothing else; Council, measuring the change itself, has
git's own content address and has NOT read a single line — the hunks are fetched
later, and only for the groups that raise something.

So this file's subject is a translation with no text in it. What it must get
right is exactly the property a fingerprint rests on: two runs over the same
content produce the same identity, and any change a reviewer would care about
produces a different one — including the two that move no bytes at all.
"""

from __future__ import annotations

from ai_council_shared.git_branches.diff_text import ChangedFile
from review_service.domain.unit_identity import measured_files


def _one(file: ChangedFile) -> str:
    return measured_files([file])[0].material_id


# --- what git's answer buys ---------------------------------------------------


def test_the_same_content_at_two_heads_carries_one_identity() -> None:
    """The whole reason the branch road can reuse anything.

    git is content-addressed, so a file untouched between two heads comes back
    with the same blob sha — and the unit's stored verdict is reused instead of
    paying for a second model pass. Nothing here reads a line of the file.
    """
    first = ChangedFile(
        operation="modified", path="api/gateway.py", blob_sha="a" * 40, mode="100644",
    )
    second = ChangedFile(
        operation="modified", path="api/gateway.py", blob_sha="a" * 40, mode="100644",
    )

    assert _one(first) == _one(second)


def test_edited_content_carries_a_different_identity() -> None:
    """The silent-dangerous direction: an identity that did NOT move over changed
    content hands back a verdict taken on code nobody has now."""
    before = ChangedFile(
        operation="modified", path="api/gateway.py", blob_sha="a" * 40, mode="100644",
    )
    after = ChangedFile(
        operation="modified", path="api/gateway.py", blob_sha="b" * 40, mode="100644",
    )

    assert _one(before) != _one(after)


def test_chmod_moves_no_bytes_and_still_moves_the_identity() -> None:
    """`chmod +x` has an identical blob on both sides.

    The one change where "already reviewed" is most expensive to get wrong — a
    file becoming executable is a review question and not a content question —
    and it is invisible to any identity built on the sha alone.
    """
    plain = ChangedFile(
        operation="modified", path="scripts/run.sh", blob_sha="c" * 40, mode="100644",
    )
    executable = ChangedFile(
        operation="modified", path="scripts/run.sh", blob_sha="c" * 40, mode="100755",
    )

    assert _one(plain) != _one(executable)


def test_two_files_with_identical_bytes_do_not_share_a_verdict() -> None:
    """Two paths, one blob — git says the same sha for both, deliberately.

    They must still be two units. The separation comes from the unit KEY, which
    the fingerprint signs alongside the material, so this test pins the property
    where a reader looks for it rather than leaving it to be rediscovered.
    """
    from review_service.domain.unit_identity import (
        DiffFile,
        OverlayWatermark,
        ReviewerIdentity,
        UnitKey,
        fingerprint,
    )

    # ONE directory on purpose. `group_units` anchors on the dirname, so two
    # paths in different directories would differ by anchor too and the test
    # would pass without the key doing any work at all.
    left, right = measured_files([
        ChangedFile(operation="added", path="pkg/left.py", blob_sha="e" * 40,
                    mode="100644"),
        ChangedFile(operation="added", path="pkg/right.py", blob_sha="e" * 40,
                    mode="100644"),
    ])
    assert left.material_id == right.material_id, (
        "git is content-addressed; identical bytes SHOULD carry one sha"
    )

    reviewer = ReviewerIdentity(reviewer_class="review", prompt_text="judge")
    overlay = OverlayWatermark(tip_sha="tip", base_sha="base")

    def sign(file: DiffFile) -> str:
        return fingerprint(
            key=UnitKey(operation="added", path=file.path),
            material=file.material_id,
            rules=(),
            reviewer=reviewer,
            group_anchor="pkg",
            overlay=overlay,
        ).value

    signed = sign(left)
    assert signed, "the fixture must be signable, or this proves nothing"
    assert signed != sign(right)


# --- the side under review has no file ----------------------------------------


def test_a_deletion_is_identified_and_never_shares_with_another_deletion() -> None:
    """A deletion carries no blob and no mode — git's answer for a side that has
    no file — and it still has material: the removed lines are what a reviewer
    reads, and anchoring has a whole verdict for a finding that quotes one.

    Signed with what the record does carry, they would all share one identity and
    hand each other's verdicts back. This is the input that catches that.
    """
    one = ChangedFile(operation="deleted", path="api/old.py")
    other = ChangedFile(operation="deleted", path="svc/gone.py")

    assert _one(one), "a deletion with no identity is re-reviewed on every run"
    assert _one(one) != _one(other)


def test_a_deletion_is_not_confused_with_the_file_that_replaced_it() -> None:
    """The coarser identity of a deletion must still be an identity of the
    DELETION — not something an added file at the same path could collide with.
    """
    deleted = ChangedFile(operation="deleted", path="api/x.py")
    added = ChangedFile(
        operation="added", path="api/x.py", blob_sha="d" * 40, mode="100644",
    )

    assert _one(deleted) != _one(added)


def test_a_file_git_gave_no_sha_for_is_left_without_an_identity() -> None:
    """The loud refusal, reached on purpose.

    A non-deletion with no blob sha is a measurement that did not answer. Handing
    it any plausible identity would make every such file share one; leaving it
    empty is what `run_review` refuses to sign, so the unit is re-reviewed and
    the cause is readable in `rechecked_because`.
    """
    unanswered = ChangedFile(operation="modified", path="api/x.py")

    assert _one(unanswered) == ""


# --- the other two facts a file carries ---------------------------------------


def test_a_binary_change_says_it_has_nothing_to_read() -> None:
    """`has_material` travels from the measurement, not from a look at hunks.

    On this road there are no hunks in hand when the unit is waived or signed —
    they are fetched after the answers — so "nothing here to read" and "not
    fetched yet" are opposite facts that only the producer can tell apart.
    """
    binary = ChangedFile(
        operation="modified", path="assets/logo.png", blob_sha="f" * 40,
        mode="100644", has_material=False,
    )

    assert measured_files([binary])[0].has_material is False


def test_a_rename_keeps_both_of_its_ends() -> None:
    """`-M` matches a rename only with both ends in the pathspec, so the second
    RPC has to be given both — and it can only carry what survives this hop."""
    moved = ChangedFile(
        operation="modified", path="api/new.py", previous_path="api/old.py",
        blob_sha="a" * 40, mode="100644",
    )

    file = measured_files([moved])[0]

    assert (file.path, file.previous_path) == ("api/new.py", "api/old.py")
    assert file.operation == "modified", (
        "a rename split into delete+add costs a re-review of content nobody "
        "touched — the whole reason `changed_files` asks git with -M"
    )


def test_the_order_the_measurement_gave_is_the_order_that_comes_back() -> None:
    """Not a preference: `run_review` counts units from this list and the reader
    of a coverage report sees them in this order. A translation that sorted would
    be a second opinion about what the change is."""
    given = [
        ChangedFile(operation="added", path="z.py", blob_sha="1" * 40, mode="100644"),
        ChangedFile(operation="added", path="a.py", blob_sha="2" * 40, mode="100644"),
    ]

    assert [f.path for f in measured_files(given)] == ["z.py", "a.py"]


def test_no_files_is_no_files_rather_than_a_refusal() -> None:
    """A branch that differs by nothing is a legitimate run covering zero units.
    The failure case is carried by `unreadable_reason` on the measurement, one
    layer up, and never by an empty list here."""
    assert measured_files([]) == ()
