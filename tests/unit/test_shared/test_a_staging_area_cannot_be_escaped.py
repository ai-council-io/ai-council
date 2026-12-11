"""Every operation on a staging path stays inside its own area.

The orchestrator stages three kinds of material on the shared `/clones` volume
beside the live clones — exported branch trees, task snapshots, and now review
material. Each one hand-rolled the same guard: resolve, `relative_to(root)`,
log and refuse when outside. Three copies of one rule, about to become four.

The rule is worth centralising because of the DIRECTION it fails in: the paths
these guards protect are `rmtree` and `unlink` targets on a volume that also
holds every project's clone, so a guard that reads a path wrongly does not
return a wrong answer — it deletes somebody's repository.
"""

from __future__ import annotations

import pathlib

import pytest
from ai_council_shared.staging import ALL_AREAS, StagingArea, slug_segment


@pytest.fixture
def volume(tmp_path: pathlib.Path) -> pathlib.Path:
    """A stand-in for the shared clones volume, with a live clone beside it."""
    (tmp_path / "a-project-id" / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "a-project-id" / "repo" / "keep.txt").write_text("live clone")
    return tmp_path


@pytest.fixture
def area(volume: pathlib.Path) -> StagingArea:
    return StagingArea(volume, "review-material")


# --- the area sits BESIDE the clones, never inside one -----------------------


def test_the_area_is_a_sibling_of_the_project_roots(area: StagingArea, volume: pathlib.Path) -> None:
    """`<clones>/<project_id>/` is Council-managed and reduced to an allow-list
    on every analysis run (`prepare_project_root._cleanup_stale_entries`), so
    material staged inside one is deleted by the next analysis — and, worse,
    indexed by the walk as a file belonging to no repository. Staging beside
    the roots is not a preference; it is what those two mechanisms force.
    """
    staged = area.path("a-project-id", "line-x")
    project_root = (volume / "a-project-id").resolve()
    with pytest.raises(ValueError):
        staged.relative_to(project_root)


def test_two_areas_on_one_volume_never_overlap(volume: pathlib.Path) -> None:
    review = StagingArea(volume, "review-material").path("p", "x")
    overlays = StagingArea(volume, "branch-overlays").path("p", "x")
    assert review != overlays
    for a, b in ((review, overlays), (overlays, review)):
        with pytest.raises(ValueError):
            a.relative_to(b)


# --- containment: the discriminating inputs are the ESCAPES ------------------


def test_a_path_inside_the_area_is_admitted(area: StagingArea) -> None:
    """The positive control. Without it a `contain` that refused everything
    would pass every escape test below and break every caller."""
    inside = area.path("proj", "unit")
    assert area.contain(inside) == inside.resolve()


@pytest.mark.parametrize(
    ("label", "candidate"),
    [
        ("dot-dot climbs out", "review-material/../a-project-id/repo"),
        ("a sibling area", "branch-overlays/proj/x"),
        ("the volume root itself", "."),
        ("a live clone", "a-project-id/repo"),
        ("prefix, not a segment", "review-material-other/x"),
    ],
)
def test_a_path_outside_the_area_is_refused(
    area: StagingArea, volume: pathlib.Path, label: str, candidate: str,
) -> None:
    """`prefix, not a segment` is the one a string comparison gets wrong:
    `str(p).startswith(str(root))` admits `/clones/review-material-other`,
    which is a different directory entirely."""
    assert area.contain(volume / candidate) is None, label


def test_a_symlink_pointing_out_of_the_area_is_refused(
    area: StagingArea, volume: pathlib.Path,
) -> None:
    """The case that makes resolution mandatory rather than tidy.

    A link inside the area whose target is a live clone passes any check made
    on the unresolved path, and the `rmtree` then follows it. This is not
    hypothetical here: `prepare_project_root` documents the same class, where
    resolving in the WRONG order would have deleted the operator's live tree.
    """
    area.path().mkdir(parents=True)
    escape = area.path("looks-inside")
    escape.symlink_to(volume / "a-project-id" / "repo")
    assert area.contain(escape) is None


# --- remove: guarded, best-effort, and it says which -------------------------


def test_remove_deletes_inside_and_reports_it(area: StagingArea) -> None:
    doomed = area.path("proj", "unit")
    doomed.mkdir(parents=True)
    (doomed / "material.txt").write_text("staged")
    assert area.remove(doomed) is True
    assert not doomed.exists()


def test_remove_refuses_outside_and_the_live_clone_survives(
    area: StagingArea, volume: pathlib.Path,
) -> None:
    """A canary in the clone, not merely `exists()` on the refused path.

    `Path.exists()` follows symlinks, so asserting the target is gone cannot
    tell 'we correctly refused' from 'we deleted what the link pointed at and
    left the link'. The canary distinguishes them — the same trap
    `prepare_project_root`'s regression tests were written against.
    """
    canary = volume / "a-project-id" / "repo" / "keep.txt"
    assert area.remove(volume / "a-project-id" / "repo") is False
    assert canary.read_text() == "live clone"


def test_remove_of_something_absent_is_not_a_failure(area: StagingArea) -> None:
    """Cleanup runs from a `finally`: a path the run never created must not
    turn a real failure into a second, misleading one."""
    assert area.remove(area.path("never", "existed")) is True


def test_remove_refuses_an_empty_path_even_from_inside_the_area(
    area: StagingArea, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`""` resolves to the CURRENT DIRECTORY, so the guard is the only thing
    standing between a caller's "nothing was staged" and `rmtree` on the area.

    Run from ANYWHERE ELSE this test is decorative and passes for the wrong
    reason — containment refuses the cwd, and the guard is never reached.
    Measured: with the guard removed and the cwd outside, every assertion here
    stayed green. Chdir-ing INTO the area is what makes the broken version
    answer wrongly, and what it answers is "the whole area is gone".

    Callers really do pass `""` — `export_branch_tree` returns it on purpose
    when there was nothing to export.
    """
    staged = area.path("proj", "unit")
    staged.mkdir(parents=True)
    (staged / "material.txt").write_text("staged")
    monkeypatch.chdir(area.root)

    assert area.remove("") is False
    assert (staged / "material.txt").read_text() == "staged"
    assert area.root.is_dir()


# --- slug: a path SEGMENT, not a path ---------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("feat/x", "feat-x"),
        ("main", "main"),
        ("release/2026-09-01", "release-2026-09-01"),
        ("../escape", "escape"),
        ("", "segment"),
        ("///", "segment"),
    ],
)
def test_slug_segment_never_yields_a_separator_or_a_climb(raw: str, expected: str) -> None:
    """A branch name legitimately contains `/`; pasted in raw it silently
    creates a nested directory the cleanup then cannot find again."""
    assert slug_segment(raw) == expected


def test_a_slugged_segment_stays_inside_the_area(area: StagingArea) -> None:
    """The property the slug exists for, asserted end to end rather than by
    reading the regex."""
    hostile = area.path("proj", slug_segment("../../a-project-id/repo"))
    assert area.contain(hostile) is not None


# --- the layout as a whole: Step 3's acceptance, as a property ---------------


def test_no_declared_area_is_nested_in_another(volume: pathlib.Path) -> None:
    """"A review run must not touch the analysis clone" is checkable here.

    Every area is a sibling, so a cleanup bounded to one can never reach into
    another's material — nor into a live clone. Asserted pairwise over the
    declared names rather than by reading three string literals.
    """
    roots = {name: StagingArea(volume, name).root.resolve() for name in ALL_AREAS}
    assert len(set(roots.values())) == len(ALL_AREAS), "two areas share a directory"
    for name, root in roots.items():
        for other_name, other in roots.items():
            if name == other_name:
                continue
            with pytest.raises(ValueError):
                root.relative_to(other)


def test_no_declared_area_can_be_mistaken_for_a_project_id(volume: pathlib.Path) -> None:
    """A project root is `<clones>/<project_id>/`, and project ids are uuids.

    An area named like one would put staged material where
    `prepare_project_root._cleanup_stale_entries` deletes it and the analysis
    walk indexes it. The uuid shape is what makes the collision inexpressible,
    so it is asserted rather than assumed.
    """
    import uuid
    for name in ALL_AREAS:
        with pytest.raises(ValueError):
            uuid.UUID(name)
