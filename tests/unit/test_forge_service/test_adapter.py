"""ForgeAdapter protocol & dataclass invariants (T1.2, ADR-024)."""
from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import ClassVar

import pytest
from forge_service.adapter import (
    Branch,
    Commit,
    ForgeAdapter,
    ForgeBranchProtection,
    LinePosition,
    MergeRequest,
    MergeRequestNote,
    MergeRequestState,
    PushCredential,
    Repo,
)


class _FakeAdapter:
    """Minimal implementation used as a structural conformance witness.

    The class is deliberately not declared as ``ForgeAdapter`` — we want
    to verify that Python's structural typing accepts a pure duck-typed
    class as the protocol target.  Pyright enforces the shape in CI.
    """

    provider: ClassVar[str] = "gitlab"

    async def list_repos(self) -> list[Repo]:
        return []

    async def get_repo(self, repo_path: str) -> Repo:
        return Repo(
            provider_repo_id=repo_path,
            full_name=repo_path,
            canonical_url=f"https://gitlab.example/{repo_path}.git",
            default_branch="main",
            private=False,
        )

    async def get_branches(self, provider_repo_id: str) -> list[Branch]:
        return []

    async def poll_since(
        self,
        provider_repo_id: str,
        branch: str,
        since_sha: str | None,
    ) -> list[Commit]:
        return []

    async def create_mr(
        self,
        provider_repo_id: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
    ) -> MergeRequest:
        now = datetime.now(UTC)
        return MergeRequest(
            provider_mr_id="mr-1",
            number=1,
            title=title,
            description=description,
            source_branch=source_branch,
            target_branch=target_branch,
            state=MergeRequestState.OPEN,
            web_url="https://example.test/mr/1",
            created_at=now,
            updated_at=now,
        )

    async def get_mr_state(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
    ) -> MergeRequest:
        return await self.create_mr(provider_repo_id, "x", "main", "t", "d")

    async def create_mr_note(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        body: str,
    ) -> MergeRequestNote:
        raise NotImplementedError

    async def create_mr_line_comment(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        body: str,
        position: LinePosition,
    ) -> MergeRequestNote:
        raise NotImplementedError

    async def list_open_mrs(
        self,
        provider_repo_id: str,
        limit: int = 100,
    ) -> list[MergeRequest]:
        return []

    async def list_merged_mrs(
        self,
        provider_repo_id: str,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[MergeRequest]:
        return []

    async def list_mr_notes(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        since: datetime | None = None,
    ) -> list[MergeRequestNote]:
        return []

    async def get_push_credential(
        self,
        provider_repo_id: str,
    ) -> PushCredential:
        return PushCredential(
            username="oauth2",
            token="short-lived",
            expires_at=datetime.now(UTC),
        )

    async def get_branch_protection(
        self,
        provider_repo_id: str,
        branch: str,
    ) -> ForgeBranchProtection:
        return ForgeBranchProtection(protected=False)


def _accepts_adapter(adapter: ForgeAdapter) -> str:
    """Type-check seam — if _FakeAdapter didn't match, pyright would flag this."""
    return adapter.provider


def test_fake_adapter_is_structurally_accepted() -> None:
    fake = _FakeAdapter()
    assert _accepts_adapter(fake) == "gitlab"


@pytest.mark.asyncio
async def test_fake_adapter_methods_are_callable() -> None:
    fake = _FakeAdapter()
    assert await fake.list_repos() == []
    assert await fake.get_branches("r") == []
    assert await fake.poll_since("r", "main", None) == []
    mr = await fake.create_mr("r", "feature", "main", "t", "d")
    assert mr.state == MergeRequestState.OPEN
    assert mr.source_branch == "feature"
    cred = await fake.get_push_credential("r")
    assert cred.username == "oauth2"


def test_dataclasses_are_frozen() -> None:
    for cls in (Repo, Branch, Commit, MergeRequest, MergeRequestNote, PushCredential):
        params = cls.__dataclass_params__  # type: ignore[attr-defined]
        assert params.frozen is True, f"{cls.__name__} should be frozen"
        assert params.slots is True, f"{cls.__name__} should use slots"


def test_repo_fields_cover_picker_needs() -> None:
    """UI repo picker needs name, clone URL, default branch, visibility — and
    whether the connection may write there (ADR-172: a repository pasted by link
    may be readable and not writable, and the picker says so)."""
    fields = {f.name for f in dataclasses.fields(Repo)}
    assert {
        "provider_repo_id",
        "full_name",
        "canonical_url",
        "default_branch",
        "private",
        "description",
        "writable",
    } == fields


def test_merge_request_state_normalises_both_forges() -> None:
    """ADR-024 mandates normalised state across GitLab and GitHub."""
    assert MergeRequestState.OPEN.value == "open"
    assert MergeRequestState.MERGED.value == "merged"
    assert MergeRequestState.CLOSED.value == "closed"
    assert MergeRequestState.LOCKED.value == "locked"


def test_push_credential_carries_provider_username() -> None:
    """ADR-024 §4 — GitLab uses ``oauth2``, GitHub uses ``x-access-token``."""
    cred = PushCredential(
        username="x-access-token",
        token="ghs_xxx",
        expires_at=datetime.now(UTC),
    )
    assert cred.username == "x-access-token"
