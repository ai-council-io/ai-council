"""`code_identity` names the code that ran: it moves when the source moves, and says "" when it cannot.

The knowledge-review queue asks a request Council's own instrument failed again only when this
identity differs from the one it failed under (`claim_review_queue.reopen_instrument_failures`). Two
ways it could lie: stay the same across a real change (the request is never asked again), or change
without one (asked every hour). And "cannot tell" must never read as an identity.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from ai_council_shared.code_identity import IDENTITY_CHARS, code_identity, source_snapshot


def _module(path: Path, name: str, source: str) -> ModuleType:
    path.write_text(source)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_identity_moves_with_the_source_and_not_with_the_order(tmp_path: Path) -> None:
    first = _module(tmp_path / "first_code.py", "first_code", "X = 1\n")
    second = _module(tmp_path / "second_code.py", "second_code", "Y = 2\n")

    before = code_identity(first, second)

    assert len(before) == IDENTITY_CHARS
    assert code_identity(second, first) == before, "the order of the arguments changed the identity"
    assert code_identity(first, second) == before, "the same source gave two identities"

    (tmp_path / "second_code.py").write_text("Y = 3\n")
    assert code_identity(first, second) != before, "a changed source kept its identity"


def test_a_module_without_readable_source_makes_the_identity_unknown() -> None:
    """``sys`` is built in: no file holds its source, so nothing can say whether it changed."""
    assert code_identity(sys) == ""


def test_a_module_named_by_its_dotted_name_has_the_identity_of_the_module_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An activity names a workflow module it must not import (RF-3.1): the same digest, no import.

    The control is the module passed as an object: if naming it read anything else — another file,
    the name without the source — the two identities would part.
    """
    package = tmp_path / "named_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "flow.py").write_text("STEP = 'one'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    other = _module(tmp_path / "other_code.py", "other_code", "Z = 1\n")

    by_name = code_identity("named_pkg.flow", other)

    assert "named_pkg.flow" not in sys.modules, "naming the module imported it"
    flow = importlib.import_module("named_pkg.flow")
    try:
        assert by_name == code_identity(flow, other), "the name and the module gave two identities"
        assert by_name == code_identity(source_snapshot("named_pkg.flow"), other), (
            "a snapshot taken by the name gave another identity"
        )
        assert len(by_name) == IDENTITY_CHARS
    finally:
        sys.modules.pop("named_pkg.flow", None)
        sys.modules.pop("named_pkg", None)


def test_a_name_no_module_answers_to_makes_the_identity_unknown() -> None:
    assert code_identity("no_such_package_anywhere.flow") == ""


def test_a_snapshot_names_the_source_it_was_taken_from_whatever_the_file_holds_later(tmp_path: Path) -> None:
    """A process runs the code it loaded, not the file as it stands now (KR-46): the identity of a
    snapshotted module must not follow its file, and the identity of a module read at each call must.

    The control is the same edit read at the call: if it did not move the identity either, the first
    assertion would hold for a function that sees no edit at all.
    """
    loaded = _module(tmp_path / "loaded_code.py", "loaded_code", "X = 1\n")
    reread = _module(tmp_path / "reread_code.py", "reread_code", "Y = 2\n")
    as_loaded = source_snapshot(loaded)
    before = code_identity(as_loaded, reread)
    assert before == code_identity(loaded, reread), "the snapshot and the file it was taken from gave two identities"

    (tmp_path / "loaded_code.py").write_text("X = 100\n")

    assert code_identity(as_loaded, reread) == before, "an edit of a snapshotted module's file moved the identity"
    assert code_identity(loaded, reread) != before, "the edit is not seen even when the file is read at the call"

    (tmp_path / "reread_code.py").write_text("Y = 200\n")

    assert code_identity(as_loaded, reread) != before, "an edit of a module read at each call kept the identity"


def test_the_digest_is_the_one_the_queue_already_holds(tmp_path: Path) -> None:
    """Known answers, taken with the function as it stood before it knew snapshots (2026-11-19, and equal
    to sha256 over ``name NUL source`` in the order of the names). A changed order or separator would make
    every identity the queue holds another one, and every instrument failure would be asked again."""
    first = _module(tmp_path / "kr46_known_a.py", "kr46_known_a", "A = 1\n")
    second = _module(tmp_path / "kr46_known_b.py", "kr46_known_b", "B = 2\n")

    assert code_identity(first) == "d0a35b967779b7ca"
    assert code_identity(second, first) == "0ff888b0ec01a73a"
    assert code_identity(source_snapshot(second), first) == "0ff888b0ec01a73a", (
        "a snapshot beside a module read at the call changed the digest"
    )
    assert code_identity(source_snapshot(first), source_snapshot(second)) == "0ff888b0ec01a73a"


def test_a_snapshot_of_a_module_without_readable_source_makes_the_identity_unknown(tmp_path: Path) -> None:
    """Taking it must not raise — it is taken while a module is imported, and a build without sources
    must still import — and the identity it gives is "", beside a readable module too."""
    readable = _module(tmp_path / "readable_code.py", "readable_code", "X = 1\n")

    assert code_identity(source_snapshot(sys)) == ""
    assert code_identity(source_snapshot(sys), readable) == ""
    assert code_identity(source_snapshot("no_such_package_anywhere.flow"), readable) == ""
