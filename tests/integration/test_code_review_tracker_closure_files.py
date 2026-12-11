"""The code-review tracker's closures name files git can find — read from the knowledge base.

## Where this gate runs, and why it is not part of the unit gate any more

`tests/unit/test_docs/test_audit_tracker_closure_files.py` checks the closures of every tracker FILE
that writes them with `+ files`, and `docs/progress-code-review.md` was by far the largest of them
(over a thousand named paths). On 2026-11-17 the tracker moved into the knowledge base — as articles of
consecutive sections and items, index `knowledge/note/087fdfbe49804b07ac45a2a1721c2350` — and the file
was deleted, so the unit gate no longer reads it. This half of the gate lives here: it reads the
tracker from a live stand's Neo4j through `tracker_from_stand.py` (it skips with the reason on a
stand that does not carry the index) and judges it with the unit gate's OWN parsers, imported and not
copied, so a fix to how a closure is read reaches both.

    uv run pytest tests/integration/test_code_review_tracker_closure_files.py -q

## What it holds

1. Every file a closure names is one git has ever known or the tree holds now (the typo gate).
2. No closure is still written with the retired `commit` field.
3. EVERY closure carries `+ files`. This tracker titles its items in prose, so the unit gate's frozen
   list (keyed by an identifier) cannot hold it, and the field alone does: all of its closures carried
   the field when it moved, and the gate keeps it that way.
4. Every entry the base holds under the tracker's title prefix is named by the index's table.

## What it does not

The unit gate's limits stand unchanged: a green run says no closure names a file that never existed,
never that it names the RIGHT file, and a path true when written and renamed since stays valid in
history. The floors below catch an empty or truncated read, not a clean one.
"""

from __future__ import annotations

import pytest

from tests.integration import tracker_from_stand as stand
from tests.unit.test_docs import test_audit_tracker_closure_files as unit_gate

INDEX = "knowledge/note/087fdfbe49804b07ac45a2a1721c2350"

#: A tracker entry's title: every article of the tracker starts with this prefix.
_ITEM_TITLE = "^Ревью-трекер: .*"

#: Floors from the file as it stood when it moved (2026-11-17: 42 articles, 409 closed items, 1 109 named
#: paths). Below them the read found a fraction of the tracker.
_MIN_PIECES = 30
_MIN_CLOSURES = 350
_MIN_NAMED_PATHS = 800


def _text() -> str:
    return stand.read_tracker(INDEX, "code-review tracker").text


def test_the_index_names_the_whole_tracker() -> None:
    """The positive control: without it every check below passes over an empty text."""
    tracker = stand.read_tracker(INDEX, "code-review tracker")
    assert len(tracker.addresses) >= _MIN_PIECES, (
        f"the index names {len(tracker.addresses)} entries, below the floor of {_MIN_PIECES}"
    )
    closures = len(unit_gate._closed_items(tracker.text))
    assert closures >= _MIN_CLOSURES, f"only {closures} closures were read, below the floor of {_MIN_CLOSURES}"


def test_every_item_entry_in_the_base_is_in_the_index() -> None:
    tracker = stand.read_tracker(INDEX, "code-review tracker")
    unlisted = stand.unlisted_by_title(tracker, _ITEM_TITLE)
    assert not unlisted, (
        "tracker entries the index's table does not name, so no gate reads them: " + "; ".join(unlisted[:10])
    )


def test_every_file_named_by_a_code_review_closure_is_one_git_can_find() -> None:
    text = _text()
    git_known = unit_gate._paths_git_has_ever_known()
    if not git_known:
        pytest.skip("not a git tree — the named paths cannot be resolved against history")
    ignored = unit_gate._ignored_paths()

    named = unit_gate._named_paths(text)
    unknown = [
        f"line {line} of the joined tracker names {candidate!r}"
        for candidate, line in named
        if candidate not in git_known and not unit_gate._is_a_real_file_now(candidate, ignored)
    ]
    assert not unknown, (
        "a code-review closure names files the repository has never had — git will still answer for "
        "them, with the wrong commits and no complaint. A file replaced before it was ever committed "
        "belongs in the note, dated, not in the field: " + "; ".join(unknown)
    )
    assert len(named) >= _MIN_NAMED_PATHS, (
        f"only {len(named)} named paths were read, below the floor of {_MIN_NAMED_PATHS} — a broken read "
        "or an abandoned format, and this check cannot go green over a population it never had"
    )


def test_no_code_review_closure_still_uses_the_retired_commit_field() -> None:
    survivors = [f"line {line}" for line in unit_gate._retired_closures(_text())]
    assert not survivors, (
        "code-review closures still written with the retired `commit` field — it cannot be filled by the "
        "hand that writes the line, and the path gate does not see these at all: " + ", ".join(survivors)
    )


def test_every_code_review_closure_names_the_files_it_touched() -> None:
    """This tracker has no identifiers, so the frozen list cannot hold it: the field alone does."""
    without = [
        unit_gate._marker_line(body)[:100]
        for body in unit_gate._closed_items(_text())
        if "+ files" not in unit_gate._marker_line(body)
    ]
    assert not without, (
        "these code-review closures name no files — add `+ files <paths|none|unrecorded>` to the marker "
        "line (`: YYYY-MM-DD + files <paths|none|unrecorded> + note`): " + " | ".join(without[:10])
    )
