"""An address the project cannot give is stated as a fact, with the step that repairs it.

`resolve_review_identity` answers "where does this repository live" for both roads to a
review checkout. When it cannot, it used to say "this project has no repository X — the
line being reviewed outlived the repository it belongs to", and the caller appended
"Next step: give the project's repository a clone URL" to every absence alike.

Both halves were wrong on the road that reached them live (2026-09-22 08:47 UTC): the id
came from an agent that had passed a repository NAME, nothing had outlived anything, and
"give it a clone URL" sent the reader to configure a repository that does not exist.

So the answer now carries three things, each measured rather than guessed:

    remote_reason      the fact — for a missing repository, beside the ones that DO exist
    remote_next_step   the repair for THAT absence, owned by the activity that knows which
    remote             empty, so no road can fetch an address nobody vouched for

## A local path is an address only when it holds git history

Measured the same day on the project the live call ended in: its one repository is the
local folder `/projects/northwind-dwh`, which is NOT a git repository — it holds three git
checkouts side by side. A review compares commits, so no base can be read there, and the
fetch that tried said "not a git repository" under the heading "this is our side". The
folder is the project's configuration, and the answer says so before anything is spent.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetProjectResponse,
    GetUserResponse,
    Project,
    Repository,
    UserInfo,
)
from orchestrator_service.activities.review_identity import resolve_review_identity

from tests.unit.grpc_stub_seam import fake_create_stub

_MODULE = "orchestrator_service.activities.review_identity"
_PROJECT = "11111111-1111-1111-1111-111111111111"
_OWNER = "33333333-3333-3333-3333-333333333333"
_API = Repository(
    id="22222222-2222-2222-2222-222222222222", name="api",
    provider="gitlab", canonical_url="https://forge/api",
)
#: A local repository at a path that holds git history — the address is the path itself.
#: The directory is made per test (`_git_tree`), so the check reads a real filesystem.
_WEB_ID = "44444444-4444-4444-4444-444444444444"


def _git_tree(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    return root


def _web(path: Path) -> Repository:
    return Repository(id=_WEB_ID, name="web", provider="local", local_path=str(path))


class _Stub:
    def __init__(self, *repositories: Repository) -> None:
        self._repositories = list(repositories)

    async def get_project(self, _req: Any) -> GetProjectResponse:  # noqa: ANN401
        return GetProjectResponse(project=Project(
            id=_PROJECT, owner_id=_OWNER, company_id="co-1",
            repositories=self._repositories,
        ))

    async def get_user(self, _req: Any) -> GetUserResponse:  # noqa: ANN401
        return GetUserResponse(user=UserInfo(id=_OWNER, role="admin"))


async def _resolve(repo_id: str, *repositories: Repository) -> dict[str, str]:
    with patch(
        f"{_MODULE}.create_stub",
        side_effect=fake_create_stub(StateServiceStub=_Stub(*repositories)),
    ):
        return await resolve_review_identity(_PROJECT, repo_id)


@pytest.mark.asyncio
async def test_a_repository_the_project_lacks_is_named_beside_the_ones_it_has(
    tmp_path: Path,
) -> None:
    web = _web(_git_tree(tmp_path / "web"))
    answer = await _resolve("northwind-dwh", _API, web)

    assert answer["remote"] == ""
    reason = answer["remote_reason"]
    assert "northwind-dwh" in reason
    for repo in (_API, web):
        assert repo.name in reason and repo.id in reason, (
            f"the reader is told what is missing and not what exists: {reason}"
        )
    assert "outlived" not in reason, (
        "the answer guesses WHY the id is unknown; it cannot know where the id came from"
    )
    assert "listed" in answer["remote_next_step"], answer


@pytest.mark.asyncio
async def test_each_absence_carries_its_own_repair() -> None:
    """Three absences, three owners. One sentence for all would send two of them to a
    repair that does not exist for their case."""
    missing = await _resolve("northwind-dwh", _API)
    no_path = await _resolve(
        "55555555-5555-5555-5555-555555555555",
        Repository(id="55555555-5555-5555-5555-555555555555", name="lost",
                   provider="local"),
    )
    no_url = await _resolve(
        "66666666-6666-6666-6666-666666666666",
        Repository(id="66666666-6666-6666-6666-666666666666", name="bare",
                   provider="gitlab"),
    )

    steps = {
        missing["remote_next_step"], no_path["remote_next_step"],
        no_url["remote_next_step"],
    }
    assert len(steps) == 3 and all(steps), steps
    assert "path" in no_path["remote_reason"]
    assert "clone URL" in no_url["remote_reason"]


@pytest.mark.asyncio
async def test_a_repository_that_can_be_addressed_carries_no_reason_at_all(
    tmp_path: Path,
) -> None:
    """The control: every assertion above would pass against an activity that refused
    everything."""
    web = _web(_git_tree(tmp_path / "web"))
    forge = await _resolve(_API.id, _API, web)
    local = await _resolve(web.id, _API, web)

    assert (forge["remote"], forge["remote_reason"], forge["remote_next_step"]) == (
        "https://forge/api", "", "",
    )
    assert (local["remote"], local["remote_reason"], local["remote_next_step"]) == (
        web.local_path, "", "",
    )


@pytest.mark.asyncio
async def test_a_worktree_whose_git_is_a_file_is_still_an_address(tmp_path: Path) -> None:
    """A `git worktree` carries `.git` as a FILE pointing at the main repository — still
    git history, and a check that asked for a directory would refuse every worktree."""
    tree = tmp_path / "slot-1"
    tree.mkdir()
    (tree / ".git").write_text("gitdir: /elsewhere/.git/worktrees/slot-1\n")

    answer = await _resolve(_WEB_ID, _web(tree))

    assert answer["remote"] == str(tree), answer


@pytest.mark.asyncio
async def test_a_local_folder_without_git_history_is_not_an_address(
    tmp_path: Path,
) -> None:
    """The live project's shape: a folder of checkouts, registered as one repository.

    The answer names the checkouts it found, because they are what the reader can act
    on — each is a repository of its own somewhere, and the folder is not.
    """
    folder = tmp_path / "northwind-dwh"
    for checkout in ("airflow", "db-setup"):
        _git_tree(folder / checkout)
    (folder / "notes").mkdir()

    answer = await _resolve(_WEB_ID, _web(folder))

    assert answer["remote"] == "", "a folder with no git history was handed out as an address"
    reason = answer["remote_reason"]
    assert "not a git repository" in reason, reason
    assert "airflow" in reason and "db-setup" in reason, reason
    assert "notes" not in reason, "a plain directory was named as a checkout"
    assert answer["remote_next_step"], answer


@pytest.mark.asyncio
async def test_a_local_path_this_installation_does_not_hold_is_named_as_such(
    tmp_path: Path,
) -> None:
    """Recorded, and absent on disk: a different repair from "record the path", and from
    "the path holds no git history"."""
    gone = await _resolve(_WEB_ID, _web(tmp_path / "moved-away"))
    folder = tmp_path / "plain"
    folder.mkdir()
    plain = await _resolve(_WEB_ID, _web(folder))

    assert gone["remote"] == "" and "not present" in gone["remote_reason"], gone
    assert gone["remote_next_step"] != plain["remote_next_step"], (gone, plain)
