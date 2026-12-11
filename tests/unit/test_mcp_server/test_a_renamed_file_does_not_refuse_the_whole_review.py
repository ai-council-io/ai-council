"""A `git mv` in the working tree refused the ENTIRE local review.

Measured 2026-09-08 on a real repository, with a control:

    SUBJECT  (two renames present)   REFUSED material_truncated
             "the numstat declares files the patch does not carry:
              moved_edit.py => moved_edit2.py, old.py => new.py"
    CONTROL  (same corpus, renames excluded)   ACCEPTED, 6 files

Cause: git's LINE-ORIENTED `--numstat` compresses a rename into one display
field — `old => new`, or the brace form `pkg/sub/{alpha.py => omega.py}` when the
two paths share a prefix — while the patch carries the two ends separately. The
integrity check compared them as plain strings, so a shape git emits routinely
read as a truncated delta and the developer was told their diff "arrived
incomplete".

The brace form is why the fix does not parse that field: reversing git's
`pprint_rename` is guessing, and a path may legally contain `{`, `}` and `" => "`.
A rename entry is counted instead, against the renames the patch itself carries.

The second half of this file is the seam the same road broke the other way: the
wire list was built with `{"operation": "modified"}` hardcoded, so
`review_service.domain.run._absent_from_the_base` could not return True on ANY
input, and `entity_rules_could_not_bind` structurally read 0 — the healthiest
value on the one road where every file may be new.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from mcp_server.tools.local_review import (
    AcceptedMaterial,
    LocalReviewRefusedError,
    Refusal,
    _wire_files,
    accept_material,
)
from review_service.domain.run import _absent_from_the_base
from review_service.domain.unit_identity import ReviewUnit, UnitKey


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    ).stdout


def _body(tag: str) -> str:
    return f"# {tag}\nvalue = {len(tag)}\n"


def _material(repo: Path) -> tuple[str, str]:
    """The pair the hook collects, produced by the flags the hook actually uses."""
    common = ("--no-color", "--no-ext-diff", "-M", "HEAD")
    return (_git(repo, "diff", *common), _git(repo, "diff", "--numstat", *common))


@pytest.fixture
def moved(tmp_path: Path) -> Path:
    """A tree holding both rename display forms plus one ordinary edit.

    `pkg/sub/alpha.py -> pkg/sub/omega.py` shares a directory, so git prints it
    with braces; `pkg/beta.py -> gamma.py` shares nothing and prints with a bare
    `=>`. The plain edit is the POSITIVE CONTROL: it must be accepted whatever the
    renames do, or "the check refuses" would be indistinguishable from "the corpus
    is broken".
    """
    repo = tmp_path / "repo"
    (repo / "pkg" / "sub").mkdir(parents=True)
    _git(repo, "init", "-q", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "pkg" / "sub" / "alpha.py").write_text(_body("alpha"))
    (repo / "pkg" / "beta.py").write_text(_body("beta"))
    (repo / "plain.py").write_text(_body("plain"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")

    _git(repo, "mv", "pkg/sub/alpha.py", "pkg/sub/omega.py")
    _git(repo, "mv", "pkg/beta.py", "gamma.py")
    (repo / "plain.py").write_text(_body("plain") + "edited = 1\n")
    _git(repo, "add", "-A")
    return repo


def _accept(patch: str, numstat: str) -> AcceptedMaterial:
    return accept_material(
        patch=patch, numstat=numstat, base_sha="base",
        resolvable_shas=frozenset({"base"}), granted=True,
    )


def test_the_corpus_really_carries_both_rename_display_forms(moved: Path) -> None:
    """Without this the test below could pass against a reader that reads neither."""
    _, numstat = _material(moved)

    assert "pkg/sub/{alpha.py => omega.py}" in numstat
    assert "pkg/beta.py => gamma.py" in numstat


def test_a_renamed_file_is_accepted_rather_than_read_as_a_truncated_delta(
    moved: Path,
) -> None:
    patch, numstat = _material(moved)

    accepted = _accept(patch, numstat)

    assert {f.path for f in accepted.files} == {
        "pkg/sub/omega.py", "gamma.py", "plain.py",
    }
    assert {f.path: f.previous_path for f in accepted.files} == {
        "pkg/sub/omega.py": "pkg/sub/alpha.py",
        "gamma.py": "pkg/beta.py",
        "plain.py": "",
    }


def test_a_patch_that_lost_a_rename_is_still_refused(moved: Path) -> None:
    """The control in the other direction: accepting renames must not accept a
    delta that genuinely arrived short.

    A truncated patch is what the check exists for, and the shape it takes here is
    a rename the census declares and the body does not carry — exactly what the
    old string comparison reported about an intact one.
    """
    patch, numstat = _material(moved)
    sections = re.split(r"(?m)^(?=diff --git )", patch)
    kept = "".join(s for s in sections if "a/pkg/beta.py" not in s.split("\n", 1)[0])
    assert kept != patch, "the corpus no longer contains the section being cut"
    assert "plain.py" in kept, (
        "only the rename may be missing; if the ordinary edit went with it the "
        "earlier by-name check fires and this test never reaches the rename count"
    )

    with pytest.raises(LocalReviewRefusedError) as caught:
        _accept(kept, numstat)

    assert caught.value.refusal is Refusal.MATERIAL_TRUNCATED
    assert "1" in caught.value.detail and "2" in caught.value.detail, (
        "the refusal must say how many renames were declared and how many "
        "arrived; a bare 'incomplete' cannot be acted on"
    )


def test_an_ordinary_edit_alone_is_still_accepted(tmp_path: Path) -> None:
    """The positive control for the whole file: no rename, nothing changes."""
    repo = tmp_path / "plain"
    repo.mkdir()
    _git(repo, "init", "-q", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "one.py").write_text(_body("one"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / "one.py").write_text(_body("one") + "edited = 1\n")
    _git(repo, "add", "-A")

    accepted = _accept(*_material(repo))

    assert [(f.operation, f.path) for f in accepted.files] == [("modified", "one.py")]


def test_the_wire_carries_what_the_reviewer_needs_to_see_a_new_file(
    tmp_path: Path,
) -> None:
    """The seam, driven through the PROJECTION that actually crosses it.

    An earlier version of this test built its units from `accepted.files` and so
    proved nothing about the wire: reverting `_wire_files` to the old constant —
    `{"operation": "modified", "previous_path": ""}` — left every test in this
    file green. The defect was never in what `accept_material` knows; it was that
    the dict handed to the gateway threw the knowledge away.

    So the units here are built from the dicts, keyed exactly as the far side keys
    them, and driven all the way to `_absent_from_the_base` — the predicate whose
    two halves were both false BY CONSTRUCTION on this road, which made
    `entity_rules_could_not_bind` read 0 where every file may be new.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "kept.py").write_text(_body("kept"))
    (repo / "was_here.py").write_text(_body("was_here"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / "kept.py").write_text(_body("kept") + "edited = 1\n")
    (repo / "brand_new.py").write_text(_body("brand_new"))
    _git(repo, "mv", "was_here.py", "now_here.py")
    _git(repo, "add", "-A")

    accepted = _accept(*_material(repo))
    wire = _wire_files(accepted.files)

    assert {d["path"]: (d["operation"], d["previous_path"]) for d in wire} == {
        "brand_new.py": ("added", ""),
        "kept.py": ("modified", ""),
        "now_here.py": ("modified", "was_here.py"),
    }

    units = [
        ReviewUnit(
            key=UnitKey(operation=d["operation"], path=d["path"]),
            previous_path=d["previous_path"],
        )
        for d in wire
    ]
    reach = {unit.key.path: _absent_from_the_base(unit) for unit in units}
    assert reach == {
        "brand_new.py": True, "now_here.py": True, "kept.py": False,
    }, (
        "a file that exists on neither the base graph nor the base tree must be "
        "counted as unreachable by entity rules — an addition by its operation, a "
        "rename by its previous path; the edited file is the control that keeps "
        "'always True' from passing"
    )
