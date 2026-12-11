"""A branch pass on a project nobody analysed fetches the tree itself (defect 973083ff).

Measured 2026-10-28 by smoke leg 16zl: a local project created and at once given "Re-read branches"
answered `could not read the repository — no directory at /clones/<project>/<repo>`. Only an
analysis's step 0 (`prepare_project_root`) put a repository into its slot, so the button read as a
breakage on every new project. The pass now materialises a missing slot with the analysis's own
code — a link for a local repository, a clone with a minted token for a forge one — and names a
fetch that failed in its `unread`, in git's words.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orchestrator_service.activities import prepare_project_root, sync_branches
from orchestrator_service.activities.sync_branches import (
    BranchRefsRefresh,
    RepoToSync,
    _tree_or_prepare,
)


@pytest.fixture
def stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    clones, projects = tmp_path / "clones", tmp_path / "projects"
    clones.mkdir()
    projects.mkdir()
    for module in (prepare_project_root, sync_branches):
        monkeypatch.setattr(module.settings, "clones_dir", clones)
    monkeypatch.setattr(prepare_project_root.settings, "projects_dir", projects)
    return SimpleNamespace(clones=clones, projects=projects, pid=str(uuid.uuid4()))


@pytest.mark.asyncio
async def test_a_local_repository_gets_its_link_and_reads(stand: SimpleNamespace) -> None:
    checkout = stand.projects / "mem0"
    (checkout / ".git").mkdir(parents=True)
    result = BranchRefsRefresh()

    tree, unreadable = await _tree_or_prepare(
        stand.pid, RepoToSync(name="mem0", repo_id="r1", provider="local", local_path=str(checkout)),
        "owner", result,
    )

    assert unreadable == "", unreadable
    assert tree == stand.clones / stand.pid / "mem0" and tree.is_symlink()
    assert result.unread == []


@pytest.mark.asyncio
async def test_a_forge_repository_is_cloned_with_a_minted_token(
    stand: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    minted: list[tuple[str, ...]] = []

    async def _mint(user: str, provider: str, repo_id: str) -> Any:  # noqa: ANN401
        minted.append((user, provider, repo_id))
        return SimpleNamespace(username="oauth2", token="t0k", error="")

    cloned: list[dict[str, Any]] = []

    async def _clone(**kw: Any) -> Any:  # noqa: ANN401
        cloned.append(kw)
        (kw["clones_dir"] / stand.pid / kw["subdir"] / ".git").mkdir(parents=True)
        return SimpleNamespace(local_clone_path="", head_sha="abc", resolved_branch="main", error="")

    monkeypatch.setattr(sync_branches, "get_forge_push_credential", _mint)
    monkeypatch.setattr(prepare_project_root, "_clone_or_pull", _clone)
    result = BranchRefsRefresh()

    _tree, unreadable = await _tree_or_prepare(
        stand.pid,
        RepoToSync(name="keycloak", repo_id="r2", provider="github", provider_repo_id="42",
                   canonical_url="https://github.com/keycloak/keycloak.git", default_branch="main"),
        "owner", result,
    )

    assert unreadable == ""
    assert minted == [("owner", "github", "42")]
    assert cloned[0]["git_token"] == "t0k" and cloned[0]["branch"] == "main"


@pytest.mark.asyncio
async def test_a_fetch_that_failed_is_named_with_its_cause(
    stand: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _mint(*_a: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(username="", token="", error="no forge connection for owner")

    async def _clone(**_kw: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(
            local_clone_path="", head_sha="", resolved_branch="",
            error="fatal: could not read Username for 'https://github.com'",
        )

    monkeypatch.setattr(sync_branches, "get_forge_push_credential", _mint)
    monkeypatch.setattr(prepare_project_root, "_clone_or_pull", _clone)
    result = BranchRefsRefresh()

    _tree, unreadable = await _tree_or_prepare(
        stand.pid, RepoToSync(name="private", repo_id="r3", provider="github", provider_repo_id="7"),
        "owner", result,
    )

    assert "could not read Username" in unreadable
    [said] = result.unread
    assert said.startswith("private: the repository could not be fetched for its first read")
    assert "no forge connection for owner" in said, "the credential outage is named beside git's words"


@pytest.mark.asyncio
async def test_a_prepared_tree_is_left_alone(
    stand: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: a tree that exists is read as it is — nothing minted, nothing fetched."""
    (stand.clones / stand.pid / "mem0" / ".git").mkdir(parents=True)

    async def _never(*_a: Any, **_k: Any) -> Any:  # noqa: ANN401
        raise AssertionError("an existing tree must not be fetched again")

    monkeypatch.setattr(sync_branches, "get_forge_push_credential", _never)
    monkeypatch.setattr(prepare_project_root, "_clone_or_pull", _never)

    _tree, unreadable = await _tree_or_prepare(
        stand.pid, RepoToSync(name="mem0", repo_id="r1", provider="github"), "owner",
        BranchRefsRefresh(),
    )

    assert unreadable == ""
