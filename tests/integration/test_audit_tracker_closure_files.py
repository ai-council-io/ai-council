"""The audit tracker's closures name files git can find — read from the knowledge base.

## Where this gate runs, and why it is not part of the unit gate any more

`tests/unit/test_docs/test_audit_tracker_closure_files.py` checks the closures of every tracker
FILE that writes them with `+ files`, and the audit tracker was one of them. On 2026-11-17 the
audit moved into the knowledge base (index `knowledge/note/9f3163cd866146dea6ae07602d9d3354`) and
its file was deleted, so the unit gate no longer reads it. The knowledge base is a running service,
not a file in the checkout, so this half of the gate lives here: it reads the tracker from a live
stand's Neo4j, the way `test_audit_tracker_ids.py` does (same fixture, same skip with the reason on
a stand that does not carry the index), and judges it with the unit gate's OWN parsers — they are
imported, not copied, so a fix to how a closure is read reaches both.

    uv run pytest tests/integration/test_audit_tracker_closure_files.py -q

## What it holds, and what it does not

1. Every file a closure names is one git has ever known or the tree holds now (the typo gate).
2. No closure is still written with the retired `commit` field.
3. A closure written from now on names its files: the closures that carried none when the gate was
   written are the unit gate's frozen list for this tracker, and nothing else may join it.

The limits are the unit gate's, unchanged: a green run says that no closure names a file that never
existed, never that the closures name the RIGHT files; a path that was true when written and has
since been renamed stays valid in history. The floor below catches an empty read, not a partial one.
"""

from __future__ import annotations

import pytest

from tests.integration.test_audit_tracker_ids import _tracker_text
from tests.unit.test_docs import test_audit_tracker_closure_files as unit_gate

#: The name the frozen list in the unit gate keys this tracker by. The document is gone; its name is
#: the key the list was written under.
_TRACKER_NAME = "audit-agentmemory-adoption.md"

#: Below this the read found almost nothing: a broken fetch or an abandoned format, not a clean tracker.
_MIN_NAMED_PATHS = 100


def test_every_file_named_by_an_audit_closure_is_one_git_can_find() -> None:
    text = _tracker_text()
    git_known = unit_gate._paths_git_has_ever_known()
    if not git_known:
        pytest.skip("not a git tree — the named paths cannot be resolved against history")
    ignored = unit_gate._ignored_paths()

    unknown: list[str] = []
    named = unit_gate._named_paths(text)
    for candidate, line in named:
        if candidate in git_known or unit_gate._is_a_real_file_now(candidate, ignored):
            continue
        unknown.append(f"line {line} of the joined tracker names {candidate!r}")

    assert not unknown, (
        "an audit closure names files the repository has never had — git will still answer for "
        "them, with the wrong commits and no complaint: " + "; ".join(unknown)
    )
    assert len(named) >= _MIN_NAMED_PATHS, (
        f"only {len(named)} named paths were read from the audit tracker, below the floor of "
        f"{_MIN_NAMED_PATHS} — a broken read or an abandoned format, and this check cannot go green "
        "over a population it never had"
    )


def test_no_audit_closure_still_uses_the_retired_commit_field() -> None:
    survivors = [f"line {line}" for line in unit_gate._retired_closures(_tracker_text())]
    assert not survivors, (
        "audit closures still written with the retired `commit` field — it cannot be filled by the "
        "hand that writes the line, and the path gate does not see these at all: " + ", ".join(survivors)
    )


def test_an_audit_closure_written_from_now_on_names_the_files_it_touched() -> None:
    frozen = unit_gate._CLOSURES_WITHOUT_FILES.get(_TRACKER_NAME, frozenset())
    bodies = unit_gate._closed_items(_tracker_text())
    assert len(frozen) < len(bodies), (
        f"the exemption list covers {len(frozen)} of {len(bodies)} audit closures — an exemption "
        "list that large is not an exemption"
    )

    unlisted: list[str] = []
    for body in bodies:
        marker = unit_gate._marker_line(body)
        if "+ files" in marker:
            continue
        identifier = unit_gate._closure_id(body)
        assert identifier, (
            "this audit closure names no files — add `+ files <paths|none>` to its marker line. (Its "
            "title carries no identifier this gate can read, so it cannot be put on the frozen list "
            f"instead.) {marker[:90]!r}"
        )
        if identifier not in frozen:
            unlisted.append(identifier)

    assert not unlisted, (
        "these audit closures name no files and are not on the frozen list, so they were written "
        "after the gate and must say what the work touched "
        "(`: YYYY-MM-DD + files <paths|none|unrecorded> + note`): " + ", ".join(sorted(unlisted))
    )
    assert len(bodies) >= unit_gate._MIN_POPULATION, (
        f"only {len(bodies)} closures were read from the audit tracker; the read is not reaching "
        "the corpus this gate is supposed to cover"
    )
