"""A repository with no forge is seeded from its COMMITS, and says so when it cannot be.

The forge path enumerates merge requests. A `provider='local'` repository has none — not few,
none — so the seed either grows a second way of asking or that half of the product is
unreachable by construction. Measured before building, on this install's `northwind-dwh` (three git
roots under one `repositories` row, 365-day window): 320 commits, 288 of which pass the
extractor's own rationale gate, several carrying ticket references. The consumer exists.

Two properties carry the weight here, and each has a test that ONLY it can turn red:

* **an unreadable clone is not an empty history.** `seed_run_status` keys eligibility on
  `HISTORY_READ`, so a lister that returned `[]` when git would not answer would mark the
  repository covered and remove it from the sweep permanently (the AF-72 shape, which cost this
  project eleven days of daily re-walks);
* **a commit's slot is its own.** `mr_work_ref`'s URL-less fallback is `mr:<id>`; a commit filed
  under it claims to be a merge request, and `is_followable_ref` would then be deciding about a
  reference to a page that does not exist.

Real git repositories in a temp directory rather than fakes: what `git log --all --since` returns,
and what an empty repository does, are git's answers, and a fake would only show that the author's
idea of git matches the author's idea of git.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.work_extractor import (
    commit_work_ref,
    is_followable_ref,
    mr_work_ref,
)
from orchestrator_service.activities.seed_knowledge_from_history import (
    HISTORY_READ,
    LocalHistoryUnreadableError,
    SeedInput,
    _list_merged_mrs,
    can_list_merge_requests,
    history_lister_for,
    history_units_for,
    list_local_commits,
    seed_knowledge_from_history,
)

_RATIONALE = (
    "Explains why the guard moved into the assembler and what that costs the caller."
)


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(  # noqa: S603
        ["git", "-c", "safe.directory=*", "-C", str(cwd), *args],  # noqa: S607
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def _repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "seed@example.invalid")
    _git(path, "config", "user.name", "Seed Test")
    return path


def _commit(repo: Path, name: str, message: str, *, age_days: int = 0) -> str:
    (repo / name).write_text("x\n")
    _git(repo, "add", name)
    stamp = time.time() - age_days * 86400
    when = f"{int(stamp)} +0000"
    subprocess.run(  # noqa: S603
        ["git", "-c", "safe.directory=*", "-C", str(repo),  # noqa: S607
         "commit", "-q", "-m", message],
        check=True, capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(repo),
             "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when},
    )
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def clones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from orchestrator_service.config import settings

    root = tmp_path / "clones"
    root.mkdir()
    monkeypatch.setattr(settings, "clones_dir", str(root))
    return root


def _local_input(**over: Any) -> SeedInput:
    base = {
        "project_id": "proj-1", "user_id": "u", "provider": "local",
        "provider_repo_id": "", "repository_id": "r", "repo_name": "tree",
    }
    base.update(over)
    return SeedInput(**base)  # type: ignore[arg-type]


class TestWhichListingCanAnswer:
    """The listing is a property of the REPOSITORY, and both halves of that are load-bearing."""

    def test_a_forge_row_is_enumerated_as_merge_requests(self) -> None:
        inp = _local_input(provider="gitlab", provider_repo_id="221")
        assert can_list_merge_requests(inp)
        assert history_lister_for(inp) is _list_merged_mrs

    def test_a_local_row_is_enumerated_as_commits(self) -> None:
        assert not can_list_merge_requests(_local_input())
        assert history_lister_for(_local_input()) is list_local_commits

    def test_a_forge_provider_without_a_repo_id_is_still_commits(self) -> None:
        """THE DISCRIMINATING INPUT — a test built only from the two clean cases is green
        against a predicate that reads the provider alone, and that predicate would send a row
        with no forge id to a listing that can only answer with a refusal."""
        inp = _local_input(provider="gitlab", provider_repo_id="")
        assert not can_list_merge_requests(inp)
        assert history_lister_for(inp) is list_local_commits


class TestTheJournalNamesTheRoadItActuallyTook:
    """A run that read COMMITS must not tell the operator it failed to list merge requests.

    Measured live 2026-08-27, the first fire after the commit road went in: eight seed runs on
    `provider='local'` rows journalled `could not list merged MRs: no directory at /clones/…`.
    Every one of those runs read commits and never contacted a forge, so the sentence sends
    whoever opens the journal to look at a forge connection that was never used — the
    `carry-the-cause-into-the-user-visible-failure-record` shape, with the cause replaced by a
    road rather than lost.

    The FORGE control is what makes this a fix rather than a deletion: dropping the noun
    everywhere would also pass the local assertion, and would take a real specific away from
    the twenty gitlab rows that legitimately say "no merged merge requests in the seed window".
    """

    def test_a_commit_road_failure_does_not_blame_merge_requests(self) -> None:
        assert history_units_for(_local_input()) == "commits"

    def test_a_forge_road_failure_still_names_merge_requests(self) -> None:
        """CONTROL — without it, `return "commits"` unconditionally passes the test above."""
        inp = _local_input(provider="gitlab", provider_repo_id="221")
        assert history_units_for(inp) == "merged merge requests"

    def test_the_noun_and_the_lister_are_decided_by_one_predicate(self) -> None:
        """The two must not be able to disagree: a row routed to commits whose journal says
        merge requests is exactly the defect above, one refactor later."""
        for inp in (
            _local_input(),
            _local_input(provider="gitlab", provider_repo_id="221"),
            _local_input(provider="gitlab", provider_repo_id=""),
        ):
            forge = history_lister_for(inp) is _list_merged_mrs
            assert forge == (history_units_for(inp) == "merged merge requests")

    @pytest.mark.asyncio
    async def test_the_reason_a_local_run_journals_carries_the_road_and_the_cause(self) -> None:
        """End to end through the real walker: what the OPERATOR reads, not what a helper returns."""
        def refuse(_i: SeedInput) -> Any:
            raise LocalHistoryUnreadableError("no git repository under /clones/p/tree")

        report = await seed_knowledge_from_history(
            _local_input(), list_mrs=refuse, capture=_never_called,
        )
        reason = report["reason"]
        assert "merged merge requests" not in reason, reason
        assert "commits" in reason, reason
        assert "no git repository under /clones/p/tree" in reason, reason
        assert report[HISTORY_READ] is False


class TestACommitCarriesItsOwnSlot:
    def test_the_reference_says_commit_and_never_merge_request(self) -> None:
        ref = commit_work_ref("airflow", "abc123")
        assert ref == "commit:airflow@abc123"
        assert not ref.startswith("mr:")

    def test_two_repositories_sharing_a_sha_do_not_share_a_slot(self) -> None:
        """A sha is unique in practice, not by rule: one project can hold a fork of another of
        its repositories (ADR-046). Without the repository the second unit would be skipped as
        'already captured'."""
        assert commit_work_ref("a", "deadbee") != commit_work_ref("b", "deadbee")

    def test_it_is_not_offered_to_a_human_as_a_link(self) -> None:
        assert not is_followable_ref(commit_work_ref("airflow", "abc123"))

    def test_control_the_forge_shape_is_untouched(self) -> None:
        assert mr_work_ref("", "42") == "mr:42"
        assert mr_work_ref("https://forge/mr/42", "42") == "https://forge/mr/42"


class TestTheCommitListing:
    async def test_commits_in_the_window_are_listed_newest_first(self, clones: Path) -> None:
        tree = _repo(clones / "proj-1" / "tree")
        _commit(tree, "old.py", f"chore: the older change. {_RATIONALE}", age_days=10)
        newest = _commit(tree, "new.py", f"feat: the newer change. {_RATIONALE}")

        units = await list_local_commits(_local_input())

        assert [u.merge_commit_sha for u in units][0] == newest
        assert len(units) == 2

    async def test_a_commit_older_than_the_window_is_not_listed(self, clones: Path) -> None:
        tree = _repo(clones / "proj-1" / "tree")
        _commit(tree, "ancient.py", f"feat: long ago. {_RATIONALE}", age_days=400)
        recent = _commit(tree, "recent.py", f"feat: lately. {_RATIONALE}")

        units = await list_local_commits(_local_input())

        assert [u.merge_commit_sha for u in units] == [recent]

    async def test_several_git_roots_under_one_row_are_one_listing(self, clones: Path) -> None:
        """The `provider='local'` layout: one `repositories` row, several repositories under it.

        Ordering must be by COMMIT TIME across roots, not by whichever root was walked first —
        otherwise the cap keeps the oldest work of the first repository and drops the newest of
        the second.
        """
        container = clones / "proj-1" / "tree"
        container.mkdir(parents=True)
        _commit(_repo(container / "alpha"), "a.py", f"feat: older, alpha. {_RATIONALE}",
                age_days=5)
        newest = _commit(_repo(container / "beta"), "b.py", f"feat: newest, beta. {_RATIONALE}")

        units = await list_local_commits(_local_input())

        assert len(units) == 2
        assert units[0].merge_commit_sha == newest
        assert {u.work_ref.split("@")[0] for u in units} == {"commit:alpha", "commit:beta"}

    async def test_the_cap_asks_for_one_more_than_it_keeps(self, clones: Path) -> None:
        """`cap + 1`, the same convention the forge listing uses so `HISTORY_TRUNCATED` can say
        that something was left out without paying to enumerate the remainder."""
        tree = _repo(clones / "proj-1" / "tree")
        for i in range(5):
            _commit(tree, f"f{i}.py", f"feat: change {i}. {_RATIONALE}", age_days=5 - i)

        units = await list_local_commits(_local_input(max_mrs=2))

        assert len(units) == 3

    async def test_a_subject_only_commit_keeps_its_subject_as_the_description(
        self, clones: Path,
    ) -> None:
        """The extractor judges `description`. Handing it an empty string would refuse the
        commit without ever reading the words its author wrote."""
        tree = _repo(clones / "proj-1" / "tree")
        _commit(tree, "a.py", f"fix: {_RATIONALE}")

        units = await list_local_commits(_local_input())

        assert units[0].description.startswith("fix:")

    async def test_a_multi_paragraph_message_stays_one_unit(self, clones: Path) -> None:
        """A commit message carries newlines, so a newline-delimited format would file each
        paragraph as its own unit of work."""
        tree = _repo(clones / "proj-1" / "tree")
        _commit(tree, "a.py", f"feat: the subject\n\n{_RATIONALE}\n\nAnd a second paragraph.")

        units = await list_local_commits(_local_input())

        assert len(units) == 1
        assert "second paragraph" in units[0].description


class TestAnUnreadableCloneIsNotAnEmptyHistory:
    """The property `seed_run_status` keys eligibility on — see the module docstring."""

    async def test_a_missing_clone_raises_rather_than_returning_nothing(
        self, clones: Path,
    ) -> None:
        with pytest.raises(LocalHistoryUnreadableError):
            await list_local_commits(_local_input())

    async def test_a_directory_that_is_not_a_repository_raises(self, clones: Path) -> None:
        (clones / "proj-1" / "tree").mkdir(parents=True)
        with pytest.raises(LocalHistoryUnreadableError):
            await list_local_commits(_local_input())

    async def test_an_unreadable_clone_leaves_the_run_eligible(self, clones: Path) -> None:
        """Driven through the REAL sweep, because the value that matters is what the journal
        keys on and that is produced two functions away from the raise."""
        report = await seed_knowledge_from_history(
            _local_input(), list_mrs=list_local_commits, capture=_never_called,
        )
        assert report.get(HISTORY_READ) is False

    async def test_control_a_readable_clone_marks_the_history_read(self, clones: Path) -> None:
        """Without this the test above is satisfied by a sweep that can never say True."""
        tree = _repo(clones / "proj-1" / "tree")
        _commit(tree, "a.py", f"feat: something. {_RATIONALE}")

        report = await seed_knowledge_from_history(
            _local_input(), list_mrs=list_local_commits, capture=_captured,
        )
        assert report.get(HISTORY_READ) is True
        assert report["captured"] == 1


async def _never_called(inp: SeedInput, mr: Any) -> dict[str, Any]:
    msg = "capture must not run when the history could not be enumerated"
    raise AssertionError(msg)


async def _captured(inp: SeedInput, mr: Any) -> dict[str, Any]:
    return {"captured": True}
