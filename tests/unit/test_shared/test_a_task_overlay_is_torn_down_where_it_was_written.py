"""The teardown must address the scope the writer used (D3).

Three call sites build a task overlay's id. Two agreed and one did not::

    writer   analysis_worker/task_local.py       overlay_project_id(pid, task_overlay_key(tid))
    reader   graph_service/domain/visibility.py  overlay_project_id(pid, task_overlay_key(tid))
    DELETER  api_gateway/routes/tasks.py         overlay_project_id(pid, tid)      <- raw id

`task_overlay_key` returns ``task/<id>``, so the deleter addressed
``{pid}::overlay/{tid}`` while the other two used ``{pid}::overlay/task/{tid}``.
`DELETE_PROJECT_DATA_BATCH` matches ``{project_id: $project_id}`` EXACTLY, not by
prefix — so the teardown hit a scope that had never held a node and reported
success. An overlay outliving its task is a picture of code nobody has, served to
whoever reads that branch.

Latent when found, not live: measured on this deployment's Neo4j, 289 731 overlay
nodes and ZERO task overlays, so nothing had yet survived a deletion. It fires on
the first task analysis followed by a task deletion.

**The fix is not "correct that one line."** The question the defect asks is why a
call obliged to match the writer can be written differently and not fail. So the
wrong form is made INEXPRESSIBLE: the key builders return an `OverlayKey`, and
`overlay_project_id` accepts nothing else. That is the project's registry rule
applied to an ARGUMENT rather than to a list — the divergence stops being
something attention has to catch.

The old test suite is why this survived: it called `overlay_project_id(PID, TASK)`
with a raw id throughout, i.e. it encoded the wrong form as the specification and
could not have failed on it.
"""

from __future__ import annotations

import pytest
from ai_council_shared.overlays import (
    OverlayKey,
    branch_overlay_id,
    branch_overlay_key,
    overlay_project_id,
    task_overlay_id,
    task_overlay_key,
)

PID = "11111111-1111-1111-1111-111111111111"
TASK = "60f2cb65-812c-4bd3-822b-0c89afb90d56"
REPO = "22222222-2222-2222-2222-222222222222"


# --- the defect itself --------------------------------------------------------


def test_the_deleter_and_the_writer_address_one_scope() -> None:
    """The discriminating input, written as the two real call shapes.

    Before the fix these produced different strings and nothing said so; the
    delete matched a scope that never held a node and returned success.
    """
    writer = overlay_project_id(PID, task_overlay_key(TASK))
    deleter = task_overlay_id(PID, TASK)
    assert writer == deleter
    assert deleter.endswith(f"::overlay/task/{TASK}")


def test_a_raw_task_id_can_no_longer_be_passed_as_a_key() -> None:
    """The form the deleter used is now unwritable rather than merely wrong.

    A test that only asserted the correct string would pass on code where the
    wrong string is still expressible — and expressible is how it got written.
    """
    with pytest.raises(TypeError, match="OverlayKey"):
        overlay_project_id(PID, TASK)  # type: ignore[arg-type]


def test_a_bare_string_that_looks_right_is_refused_too() -> None:
    """A hand-spelled `"task/<id>"` LOOKS right and is refused anyway: it is the same defect one attempt later: it
    happens to be correct today and carries no guarantee that it tracks the
    builder if the layout ever changes."""
    with pytest.raises(TypeError, match="OverlayKey"):
        overlay_project_id(PID, f"task/{TASK}")  # type: ignore[arg-type]


# --- the branch half must keep working ---------------------------------------


def test_a_branch_overlay_id_agrees_with_the_long_form() -> None:
    assert branch_overlay_id(PID, REPO, "feat/x") == overlay_project_id(
        PID, branch_overlay_key(REPO, "feat/x"))


def test_a_branch_and_a_task_overlay_of_one_project_are_different_places() -> None:
    """A task's work tree holds changes nobody else can see; merging the two
    would publish them to everyone reading that branch."""
    assert task_overlay_id(PID, TASK) != branch_overlay_id(PID, REPO, "feat/x")


# --- the refusals that already existed must survive the change ---------------


def test_an_overlay_cannot_be_layered_on_an_overlay() -> None:
    with pytest.raises(ValueError, match="already an overlay"):
        overlay_project_id(task_overlay_id(PID, TASK), task_overlay_key("other"))


@pytest.mark.parametrize("bad", ["", "   "])
def test_half_an_identity_is_still_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        task_overlay_id(bad, TASK)
    with pytest.raises(ValueError):
        task_overlay_id(PID, bad)


def test_the_key_carries_its_own_value() -> None:
    """The positive control for the type guard: an `OverlayKey` must still be a
    real value, or the guard could be satisfied by anything at all."""
    key = task_overlay_key(TASK)
    assert isinstance(key, OverlayKey)
    assert key.value == f"task/{TASK}"
