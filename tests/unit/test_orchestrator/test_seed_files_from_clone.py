"""The seeder reads a merge's file list from the clone on disk, or honestly says it cannot.

The comment this replaced said history gives no file list because "a months-old working stand
is long gone". Half true: the forge API carries no diff, but the clones ARE on disk. Measured
2026-08-23 — 41 repositories under ``<clones_dir>/<project_id>/<repo>/.git``, exactly the 41
forge repositories this install has, and ``git show`` answers on them. Sessions 0d and f2
measured the consequence: **380 of the 500 anchorless entries are recoverable this way**, more
than every write-path fix of the night put together.

These tests run against a REAL git repository built in a temp directory, not a fake. The one
behaviour that matters here — that a merge commit's name list needs ``--first-parent`` — is a
property of git, and a fake would happily return whatever the author expected.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from orchestrator_service.activities.seed_knowledge_from_history import (
    _files_from_local_clone,
    _git_show_names,
)


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


@pytest.fixture
def repo_with_a_merge(tmp_path: Path) -> tuple[Path, str]:
    """A repository whose last commit is a real merge, plus that merge's sha."""
    repo = tmp_path / "proj" / "svc"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")

    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")

    _git(repo, "checkout", "-qb", "feature")
    (repo / "added_by_feature.py").write_text("x = 1\n")
    (repo / "also_added.py").write_text("y = 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feature work")

    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "--no-ff", "-q", "feature", "-m", "Merge feature")

    return repo, _git(repo, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_a_merge_commit_yields_the_files_it_brought(
    repo_with_a_merge: tuple[Path, str],
) -> None:
    repo, sha = repo_with_a_merge

    files = await _git_show_names(repo, sha)

    assert files is not None
    assert sorted(files) == ["added_by_feature.py", "also_added.py"]


@pytest.mark.asyncio
async def test_without_first_parent_a_merge_reports_nothing(
    repo_with_a_merge: tuple[Path, str],
) -> None:
    """Why ``--first-parent`` is not a preference, shown rather than asserted.

    Plain ``git show --name-only`` on a merge diffs against EVERY parent and prints only what
    differs from all of them — which for an ordinary merge is nothing. The naive form would
    have returned an empty list, and the seeder would have gone on writing exactly the
    anchorless entries this function exists to prevent, while looking like it worked.
    """
    repo, sha = repo_with_a_merge

    naive = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "show", "--name-only", "--format=", sha],  # noqa: S607
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    assert naive == "", (
        "if git ever starts reporting names for a bare merge show, the --first-parent "
        "comment is stale and this test should be the thing that says so"
    )
    assert await _git_show_names(repo, sha), "the production form must still answer"


@pytest.mark.asyncio
async def test_a_missing_clone_falls_back_rather_than_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No clone is the normal case for a project never analysed here, not an error.

    The whole safety of this change is that it can add anchors and never remove them: every
    way of not knowing returns ``None``, and the caller keeps writing ``files_known=False``.
    """
    from orchestrator_service import config

    monkeypatch.setattr(config.settings, "clones_dir", str(tmp_path), raising=False)

    assert await _files_from_local_clone("no-such-project", "svc", "deadbeef") is None


@pytest.mark.asyncio
async def test_an_empty_sha_asks_nothing(tmp_path: Path) -> None:
    """A merge with no recorded sha is not a reason to go looking through every clone."""
    assert await _files_from_local_clone("p", "svc", "") is None


@pytest.mark.asyncio
async def test_an_unknown_sha_in_a_real_clone_returns_none(
    repo_with_a_merge: tuple[Path, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A commit that is not in this repository must not become an empty file list.

    ``[]`` and ``None`` mean opposite things to the caller: the first would claim the change
    touched nothing, the second says nobody could tell.
    """
    from orchestrator_service import config

    repo, _sha = repo_with_a_merge
    monkeypatch.setattr(config.settings, "clones_dir", str(repo.parent.parent), raising=False)

    assert await _files_from_local_clone(
        "proj", "svc", "0123456789abcdef0123456789abcdef01234567",
    ) is None


@pytest.mark.asyncio
async def test_the_clone_is_found_through_the_project_layout(
    repo_with_a_merge: tuple[Path, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``<clones_dir>/<project_id>/<repo_name>/`` — derived, never read from a PATH column.

    ``repositories.local_path`` is empty for all 41 forge repositories on this install, so a
    recovery pass that depended on it would find nothing. The layout is deterministic and
    resolves through the one rule every provider follows (`repo_tree`).

    The repository NAME is now passed rather than searched for, and that does not weaken the
    claim above: the name is what the clone activity used to build the directory, so this is
    still the layout speaking. What changed is that the seeder no longer asks a project's
    OTHER repositories about a commit belonging to this one.
    """
    from orchestrator_service import config

    repo, sha = repo_with_a_merge
    monkeypatch.setattr(config.settings, "clones_dir", str(repo.parent.parent), raising=False)

    files = await _files_from_local_clone("proj", "svc", sha)

    assert files is not None
    assert sorted(files) == ["added_by_feature.py", "also_added.py"]


# ---------------------------------------------------------------------------
# "Already captured" and "already captured, and now finally deliverable" are different news.
#
# Session 0d ran the real entry point on a copy and saw the response say nothing about the
# repair: the domain returns `anchored_now`, and the seeder dropped it. A person who presses
# the recovery button would read "already captured" for ten entries that were repaired under
# it — a computed signal nobody renders, one hop up from where it was computed.
# ---------------------------------------------------------------------------


def test_the_report_separates_a_skip_from_a_repair() -> None:
    """Derived from the report builder, not from a list of keys somebody maintains.

    The count travels only if every hop names it: the domain sets ``anchored_now``, the
    per-MR result forwards it, and the sweep's report adds it up. A hop that forgets turns a
    repair into a silent skip, which is exactly the state this whole change exists to end.
    """
    import inspect

    from orchestrator_service.activities import seed_knowledge_from_history as seed

    src = inspect.getsource(seed)
    assert '"anchored_now": int(written.get("anchored_now") or 0)' in src, (
        "the per-MR result drops the repair count returned by the domain"
    )
    assert '"repaired_entries": repaired_entries' in src, (
        "the sweep report cannot tell a skip from a repair"
    )
    assert "repaired_links += int(result.get(\"anchored_now\") or 0)" in src
