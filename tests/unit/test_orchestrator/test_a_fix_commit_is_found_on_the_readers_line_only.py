"""DF-7.5: a commit that says "Fixes <short id>" is found by git on the reader's line, and only there.

Real git repositories, because everything judged here belongs to git: which commits a ref reaches, what
``git log --grep`` lets through, what ``list_branches`` names. A fixture would only show that the author's idea of
git agrees with itself.

The discriminating inputs: a fix commit that lives ONLY on a side branch (the default branch must not see it), a
commit that names the id WITHOUT the verb (it must never match), and a reader whose branch is not in the clone (its
base decides, and the side branch's commit is not on it).
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.defect_fix_commits import defects_named_fixed
from orchestrator_service.activities.defect_fix_commits import (
    EVERY_BRANCH,
    commits_fixing,
    line_revision,
)

FIXED_ON_SIDE = "abcdef12"
FIXED_ON_MAIN = "deadbeef"
NAMED_ONLY = "0badf00d"


@pytest.fixture(autouse=True)
def _no_ambient_git_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    # An exported GIT_DIR turns a test's `git init/commit` into writes on the real repository
    # (knowledge/note/103f65e40cbf40db9d3fd1ab9971b56d).
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(repo: Path, name: str, message: str) -> str:
    (repo / name).write_text(message, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> dict[str, str]:
    """main: root → "names 0badf00d" (no verb) → "Fixed: deadbeef"; side (from root): "Fixes abcdef12 …"."""
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    root = _commit(path, "a.txt", "root")
    _git(path, "checkout", "-q", "-b", "side")
    side = _commit(path, "b.txt", f"Fixes {FIXED_ON_SIDE}: guard the empty list\n\nAlso fixes 12345678 and 9abcdef0.")
    _git(path, "checkout", "-q", "main")
    _commit(path, "c.txt", f"Mention {NAMED_ONLY} in passing, nothing fixed")
    main = _commit(path, "d.txt", f"Fixed: {FIXED_ON_MAIN}")
    return {"path": str(path), "root": root, "side": side, "main": main}


def _found(repo: dict[str, str], branch: str, base: str = "") -> dict[str, list[str]]:
    path = Path(repo["path"])
    wanted = {FIXED_ON_SIDE, FIXED_ON_MAIN, NAMED_ONLY, "12345678", "9abcdef0"}

    async def run() -> dict[str, list[str]]:
        line = await line_revision(path, branch, base, "main")
        assert line.revs, line.reason
        commits, why = await commits_fixing(path, line.revs, wanted)
        assert not why
        return {sha: ids for sha, _subject, ids in commits}

    return asyncio.run(run())


def test_the_side_branch_finds_its_own_fix_commit(repo: dict[str, str]) -> None:
    assert _found(repo, "side") == {repo["side"]: sorted([FIXED_ON_SIDE, "12345678", "9abcdef0"])}


def test_the_default_branch_does_not_see_a_fix_made_on_a_side_branch(repo: dict[str, str]) -> None:
    assert _found(repo, "main") == {repo["main"]: [FIXED_ON_MAIN]}


def test_a_commit_that_names_the_id_without_the_verb_is_not_a_fix(repo: dict[str, str]) -> None:
    found = _found(repo, EVERY_BRANCH)
    assert NAMED_ONLY not in {i for ids in found.values() for i in ids}
    assert set(found) == {repo["side"], repo["main"]}


def test_a_branch_not_in_the_clone_reads_its_base_and_says_so(repo: dict[str, str]) -> None:
    line = asyncio.run(line_revision(Path(repo["path"]), "unpushed/task", repo["root"], "main"))
    assert line.revs == (repo["root"],)
    assert "not in Council's clone" in line.searched
    assert _found(repo, "unpushed/task", repo["root"]) == {}


@pytest.mark.parametrize("base", ["--all", "HEAD", "main"])
def test_a_base_that_is_not_a_sha_is_never_handed_to_git(repo: dict[str, str], base: str) -> None:
    line = asyncio.run(line_revision(Path(repo["path"]), "unpushed/task", base, "main"))
    assert line.revs == (repo["main"],) and line.searched.startswith("the default branch main")


def test_without_branch_or_base_the_default_branch_is_read_and_named(repo: dict[str, str]) -> None:
    line = asyncio.run(line_revision(Path(repo["path"]), "", "", "main"))
    assert line.revs == (repo["main"],)
    assert line.searched.startswith("the default branch main")


@pytest.mark.parametrize(
    ("message", "ids"),
    [
        ("Fixes abcdef12", {"abcdef12"}),
        ("fix: ABCDEF12", {"abcdef12"}),
        ("Fixed abcdef12, 12345678 and 9abcdef0", {"abcdef12", "12345678", "9abcdef0"}),
        ("Fixes abcdef12 & 12345678", {"abcdef12", "12345678"}),
        ("see abcdef12", set()),
        ("Fixes abcdef123", set()),
        ("prefixes abcdef12", set()),
        ("Fixes the bug in abcdef12", set()),
    ],
)
def test_the_phrase_reads_the_verb_and_the_short_ids_after_it(message: str, ids: set[str]) -> None:
    assert defects_named_fixed(message) == ids


def test_every_key_the_activity_sets_crosses_the_rpc_and_the_gateway(
    repo: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real activity on a real clone, its answer through the servicer's mapper, then the gateway's model: a hop
    that dropped `repositories` would make "nothing was searched" read as "nothing fixes it"."""
    import dataclasses

    from ai_council_proto.ai_council.orchestrator.v1 import FindDefectFixCommitsResponse
    from api_gateway.routes.defects import FixCommitsResponse
    from orchestrator_service import defect_fix_rpcs
    from orchestrator_service.activities import defect_fix_commits as activity
    from orchestrator_service.activities.sync_branches import ReposToSync, RepoToSync

    clones = tmp_path / "clones"
    (clones / "p1").mkdir(parents=True)
    (clones / "p1" / "repo").symlink_to(repo["path"])
    monkeypatch.setattr(activity.settings, "clones_dir", str(clones))

    async def repos(_project_id: str, _requester: str, *, deadline: float | None) -> ReposToSync:
        assert deadline is not None and deadline > activity.FIX_COMMITS_ACTIVITY_SECONDS
        return ReposToSync(repos=[RepoToSync(name="repo", repo_id="r1", default_branch="main")])

    monkeypatch.setattr(activity, "_resolve_repos", repos)
    outcome = asyncio.run(activity.find_defect_fix_commits("p1", "side", "", [FIXED_ON_SIDE]))

    assert outcome["commits"] == [
        {"repo_id": "r1", "sha": repo["side"], "subject": f"Fixes {FIXED_ON_SIDE}: guard the empty list",
         "defect_ids": [FIXED_ON_SIDE]},
    ]
    assert outcome["repositories"] == [
        {"repo_id": "r1", "repo_name": "repo", "searched": "branch side", "shallow": False, "reason": ""},
    ]
    response = defect_fix_rpcs.response_of(outcome)
    assert response.commits[0].sha == repo["side"] and response.repositories[0].searched == "branch side"
    proto_fields = {f.name for f in dataclasses.fields(FindDefectFixCommitsResponse)}
    assert set(outcome) <= proto_fields, f"the RPC drops {set(outcome) - proto_fields}"
    assert set(FixCommitsResponse.model_fields) == proto_fields, "the gateway's model declares every RPC field"


def test_find_defect_fix_commits_carries_a_bounded_payload_at_ten_times_the_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bounded by construction (the Temporal wall gate): 250 fix commits with 5 000-character subjects, against a
    largest measured of one, still answer at most `FIX_COMMITS_MAX` commits of `FIX_SUBJECT_MAX` characters, and the
    whole result fits under the 2 MiB payload wall ten times over."""
    import json

    from ai_council_shared.defect_fix_commits import FIX_COMMITS_MAX, FIX_SUBJECT_MAX
    from orchestrator_service.activities import defect_fix_commits as activity
    from orchestrator_service.activities.sync_branches import ReposToSync, RepoToSync

    path = tmp_path / "clones" / "p1" / "repo"
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    for n in range(250):
        _git(path, "commit", "-q", "--allow-empty", "-m", f"Fixes {FIXED_ON_SIDE} {n} " + "x" * 5000)
    monkeypatch.setattr(activity.settings, "clones_dir", str(tmp_path / "clones"))

    async def repos(_project_id: str, _requester: str, *, deadline: float | None) -> ReposToSync:
        return ReposToSync(repos=[RepoToSync(name="repo", repo_id="r1", default_branch="main")])

    monkeypatch.setattr(activity, "_resolve_repos", repos)
    ids = [f"{n:08x}" for n in range(1000)] + [FIXED_ON_SIDE]
    outcome = asyncio.run(activity.find_defect_fix_commits("p1", "main", "", ids))

    assert len(outcome["commits"]) == FIX_COMMITS_MAX and outcome["cut"] is True
    assert max(len(c["subject"]) for c in outcome["commits"]) == FIX_SUBJECT_MAX
    weight = max(len(json.dumps(outcome)), len(json.dumps(ids)))
    assert weight * 10 < 2 * 1024 * 1024, weight
