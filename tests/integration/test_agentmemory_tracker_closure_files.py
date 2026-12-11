"""The agentmemory tracker's closures name files git can find — read from the knowledge base.

## Where this gate runs, and why it is not part of the unit gate any more

`tests/unit/test_docs/test_audit_tracker_closure_files.py` used to read every tracker FILE under `docs/`
that writes its closures with `+ files`, and `docs/progress-agentmemory-adoption.md` was the last one
left. On 2026-11-17 the tracker moved into the knowledge base — as articles of consecutive sections and
items, index `knowledge/note/a39c66be57744658963d961b7e66f4bb` — and the file was deleted, so the unit
gate keeps only the parsers (and the tests of them on synthetic closures) and this file holds the
agentmemory tracker's half. It reads the tracker from a live stand's Neo4j through
`tracker_from_stand.py` (it skips with the reason on a stand that does not carry the index) and judges
it with the unit gate's OWN parsers, imported and not copied.

    uv run pytest tests/integration/test_agentmemory_tracker_closure_files.py -q

## What it holds

1. Every file a closure names is one git has ever known or the tree holds now (the typo gate).
2. No closure is still written with the retired `commit` field.
3. A closure written from now on names its files; the three that carried none when the gate was written
   are the unit gate's frozen list for this tracker, and nothing else may join it.
4. The format declaration and the queue command that writes closures agree: the declaring line still
   offers `+ files`, does not offer the retired field again, and the command still writes `+ files `.
5. Every article the base holds under the tracker's title prefix is named by the index's table.

## What it does not

The unit gate's limits stand unchanged: a green run says no closure names a file that never existed, not
that it names the RIGHT file. The other trackers that moved in the same change (workspace, rbac,
multi-repo, branch-scoped knowledge, pluggable analyzers) never wrote the field, so there is nothing of
this kind to hold for them.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.integration import tracker_from_stand as stand
from tests.unit.test_docs import test_audit_tracker_closure_files as unit_gate

INDEX = "knowledge/note/a39c66be57744658963d961b7e66f4bb"
_TRACKER_NAME = "progress-agentmemory-adoption.md"
_TITLE = "^Прогресс agentmemory: .*"
_COMMAND = pathlib.Path(__file__).resolve().parents[2] / ".claude" / "commands" / "next-agentmemory-task.md"

#: Floors from the tracker as it stood when it moved (2026-11-17: 12 articles, 38 named paths, 66 closures).
_MIN_PIECES = 8
_MIN_NAMED_PATHS = 20
_MIN_CLOSURES = 40


def _tracker() -> stand.Tracker:
    return stand.read_tracker(INDEX, "agentmemory tracker")


def test_the_index_names_the_whole_tracker() -> None:
    """The positive control: without it every check below passes over an empty text."""
    tracker = _tracker()
    assert len(tracker.addresses) >= _MIN_PIECES, (
        f"the index names {len(tracker.addresses)} entries, below the floor of {_MIN_PIECES}"
    )
    closures = len(unit_gate._closed_items(tracker.text))
    assert closures >= _MIN_CLOSURES, f"only {closures} closures were read, below the floor of {_MIN_CLOSURES}"


def test_every_entry_in_the_base_is_in_the_index() -> None:
    unlisted = stand.unlisted_by_title(_tracker(), _TITLE)
    assert not unlisted, (
        "tracker entries the index's table does not name, so no gate reads them: " + "; ".join(unlisted[:10])
    )


def test_every_file_named_by_an_agentmemory_closure_is_one_git_can_find() -> None:
    text = _tracker().text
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
        "an agentmemory closure names files the repository has never had — git will still answer for "
        "them, with the wrong commits and no complaint: " + "; ".join(unknown)
    )
    assert len(named) >= _MIN_NAMED_PATHS, (
        f"only {len(named)} named paths were read, below the floor of {_MIN_NAMED_PATHS} — a broken read "
        "or an abandoned format, and this check cannot go green over a population it never had"
    )


def test_no_agentmemory_closure_still_uses_the_retired_commit_field() -> None:
    survivors = [f"line {line}" for line in unit_gate._retired_closures(_tracker().text)]
    assert not survivors, (
        "agentmemory closures still written with the retired `commit` field — it cannot be filled by the "
        "hand that writes the line, and the path gate does not see these at all: " + ", ".join(survivors)
    )


def test_an_agentmemory_closure_written_from_now_on_names_the_files_it_touched() -> None:
    frozen = unit_gate._CLOSURES_WITHOUT_FILES.get(_TRACKER_NAME, frozenset())
    bodies = unit_gate._closed_items(_tracker().text)
    assert len(frozen) < len(bodies), (
        f"the exemption list covers {len(frozen)} of {len(bodies)} closures — an exemption list that large "
        "is not an exemption"
    )
    unlisted: list[str] = []
    for body in bodies:
        marker = unit_gate._marker_line(body)
        if "+ files" in marker:
            continue
        identifier = unit_gate._closure_id(body)
        assert identifier, (
            "this closure names no files — add `+ files <paths|none>` to its marker line. (Its title "
            f"carries no identifier this gate can read, so it cannot be frozen instead.) {marker[:90]!r}"
        )
        if identifier not in frozen:
            unlisted.append(identifier)
    assert not unlisted, (
        "these closures name no files and are not on the frozen list, so they were written after the "
        "gate and must say what the work touched (`: YYYY-MM-DD + files <paths|none|unrecorded> + note`): "
        + ", ".join(sorted(unlisted))
    )


def test_the_closure_format_and_the_command_that_writes_it_agree() -> None:
    """The format is declared in one place and performed in another, so they can drift.

    They already did, in the other direction: the queue command wrote the retired field as a hardcoded
    literal, so every agent following it produced the same unusable value while the format declaration
    went on offering a choice.
    """
    if not _COMMAND.exists():
        pytest.skip(f"{_COMMAND.name} is absent — nothing to compare")
    declaring = re.search(r"^-\s*`\[x\]`.*$", _tracker().text, re.MULTILINE)
    assert declaring, (
        "the completed-line format is no longer declared in the tracker preamble — the closure format now "
        "lives somewhere this gate cannot see"
    )
    line = declaring.group(0)
    assert "+ files " in line, (
        "the completed-line format no longer declares the files field — if it was replaced, this gate and "
        f"the command that writes it need replacing with it. Declares: {line}"
    )
    assert "commit <short-sha" not in line, (
        "the retired commit field is being declared again — it cannot be filled by the hand that writes "
        "the line, which is what the tracker's own audit established"
    )
    assert "+ files " in _COMMAND.read_text(encoding="utf-8"), (
        "the queue command no longer writes the files field, so closures it produces will not carry one "
        "and this gate will pass on an empty population"
    )
