"""A code task names its files as the checkout it is reviewed in holds them (KC-2.19, R-KR-50, R-KR-56).

The graph stores a path from the PROJECT root, where each repository is a directory: `setup.sh` of
the repository `ai-council` is `ai-council/setup.sh` (`orchestrator_service.coordinates`). The
reviewer's checkout, and the review clone its diff is read from, hold ONE repository, where the same
file is `setup.sh`. Handed on as stored, the path names nothing there: git answers that the file
did not change, the task carries no diff, and the reviewer is pointed at a file its checkout does not
have. The unit tests of the diff gave it repository paths (`m.py`) — the shape nobody produces.
Measured on the stand 2026-10-08, read-only: none of 219 answered code tasks quoted a diff.

The path is taken from its producer here — the inventory that writes `:File.path` (and every
symbol's `file_path` is spelt the same way from the same root) — not typed by hand.

WHAT TURNS THESE RED: the symbols' paths handed on as the graph stores them; the repository segment
taken off a path that does not carry it (an overlay written before the segment, a project whose root
is its repository); the review's identity not naming its repository.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_plugins.l1_structure.filesystem import scan_filesystem
from ai_council_proto.ai_council.state.v1 import (
    GetProjectResponse,
    GetUserResponse,
    Project,
    Repository,
    UserInfo,
)
from ai_council_shared.agent_job_contract import (
    KnowledgeReviewInput,
    KnowledgeReviewItem,
    KnowledgeReviewSymbol,
)
from ai_council_shared.knowledge_review import TaskMaterial, knowledge_review_prompt
from ai_council_shared.staging import KNOWLEDGE_REVIEW_AREA, REVIEW_MATERIAL_AREA
from orchestrator_service.activities import knowledge_review as steps
from orchestrator_service.activities.knowledge_review import EvidenceAsk
from orchestrator_service.activities.review_identity import resolve_review_identity
from orchestrator_service.config import settings
from orchestrator_service.coordinates import repo_relative
from orchestrator_service.workflows import knowledge_review as run

from tests.unit.grpc_stub_seam import fake_create_stub

pytestmark = pytest.mark.requirement("R-KR-50", "R-KR-56")

PID, REPO_ID, RUN = "11111111-2222-3333-4444-555555555555", "repo-1", "run-1"
REPO_NAME = "ai-council"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """The review clone of the repository: the script changed between two commits."""
    repo = tmp_path / REVIEW_MATERIAL_AREA / PID / REPO_ID
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.org")
    _git(repo, "config", "user.name", "t")
    (repo / "setup.sh").write_text("#!/bin/bash\nuv sync --all-packages\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "one")
    first = _git(repo, "rev-parse", "HEAD")
    (repo / "setup.sh").write_text("#!/bin/bash\nuv sync --frozen\n")
    _git(repo, "commit", "-q", "-am", "two")
    monkeypatch.setattr(settings, "clones_dir", str(tmp_path))
    return first, _git(repo, "rev-parse", "HEAD")


def _stored_path(tmp_path: Path) -> str:
    """`setup.sh`'s path as the analysis writes it: the project root holds the repository."""
    root = tmp_path / "project"
    (root / REPO_NAME).mkdir(parents=True)
    (root / REPO_NAME / "setup.sh").write_text("#!/bin/bash\n")
    (path,) = [
        str(n.properties["path"]) for n in scan_filesystem(PID, root).nodes
        if n.label == "File" and str(n.properties["path"]).endswith("setup.sh")
    ]
    return path


def _task(path: str, first: str) -> KnowledgeReviewItem:
    return KnowledgeReviewItem(
        request_fqn="r1", entry_fqn=f"{PID}::knowledge/note/install", entry_title="install",
        from_commit=first,
        symbols=[KnowledgeReviewSymbol(
            identity=f"file/{path}", name="setup.sh", kind="File", file_path=path,
            fingerprint_now="fp-2", fingerprint_checked="fp-1",
        )],
    )


async def _staged_for(item: KnowledgeReviewItem, to: str, tmp_path: Path) -> tuple[str, str]:
    [staged] = (await steps.stage_knowledge_review_evidence(PID, RUN, REPO_ID, to, [EvidenceAsk(
        request_fqn=item.request_fqn, from_commit=item.from_commit,
        files=run._evidence_files(item),  # noqa: SLF001 — the workflow's own step
    )])).evidence
    if not staged.evidence_ref:
        return "", staged.note
    return (tmp_path / KNOWLEDGE_REVIEW_AREA / PID / RUN / staged.evidence_ref).read_text(), staged.note


async def test_the_task_of_a_script_carries_the_script_s_diff(
    clone: tuple[str, str], tmp_path: Path,
) -> None:
    first, second = clone
    stored = _stored_path(tmp_path)
    assert stored == f"{REPO_NAME}/setup.sh", "the graph's coordinates are the project's"

    item = _task(stored, first)
    run._to_the_checkout([item], REPO_NAME)  # noqa: SLF001 — the workflow's own step

    diff, note = await _staged_for(item, second, tmp_path)
    assert "+uv sync --frozen" in diff and "-uv sync --all-packages" in diff, note


async def test_handed_on_as_stored_the_path_names_nothing_in_the_clone(
    clone: tuple[str, str], tmp_path: Path,
) -> None:
    """Control: the same task without the step is the defect — no diff, and a note blaming git."""
    first, second = clone
    diff, note = await _staged_for(_task(_stored_path(tmp_path), first), second, tmp_path)
    assert diff == ""
    assert note == steps.evidence_note(steps.EVIDENCE_NO_LINE_CHANGE), (
        "the reason is the table's, not a wording of its own"
    )


def test_the_reviewer_is_pointed_at_the_file_its_checkout_holds(tmp_path: Path) -> None:
    item = _task(_stored_path(tmp_path), "c1")
    run._to_the_checkout([item], REPO_NAME)  # noqa: SLF001 — the workflow's own step

    prompt = knowledge_review_prompt(
        KnowledgeReviewInput(project_id=PID, items=[item]), {item.request_fqn: TaskMaterial(body="b")},
    )
    assert "— setup.sh (its code changed)" in prompt
    assert f"{REPO_NAME}/setup.sh" not in prompt


@pytest.mark.parametrize(("path", "repo_name", "expected"), [
    ("ai-council/services/x.py", "ai-council", "services/x.py"),
    ("services/x.py", "ai-council", "services/x.py"),  # an overlay written before the segment
    ("ai-council/x.py", "", "ai-council/x.py"),  # the repository is the project root
    ("ai-council-extra/x.py", "ai-council", "ai-council-extra/x.py"),  # a segment, not a prefix
    ("", "ai-council", ""),
])
def test_only_the_repository_s_own_segment_comes_off(path: str, repo_name: str, expected: str) -> None:
    assert repo_relative(path, repo_name) == expected


class _State:
    async def get_project(self, _req: Any) -> GetProjectResponse:  # noqa: ANN401
        return GetProjectResponse(project=Project(
            id=PID, owner_id="o-1", company_id="co-1",
            repositories=[Repository(
                id=REPO_ID, name=REPO_NAME, provider="gitlab", canonical_url="https://forge/ai-council",
            )],
        ))

    async def get_user(self, _req: Any) -> GetUserResponse:  # noqa: ANN401
        return GetUserResponse(user=UserInfo(id="o-1", role="admin"))


@pytest.mark.parametrize(("repo_id", "expected"), [(REPO_ID, REPO_NAME), ("missing", "")])
async def test_the_review_identity_names_its_repository(repo_id: str, expected: str) -> None:
    """The step's input: the directory the repository is under the project root
    (`Repository.name`), read where the review reads the rest of the repository's identity."""
    with patch(
        "orchestrator_service.activities.review_identity.create_stub",
        side_effect=fake_create_stub(StateServiceStub=_State()),
    ):
        identity = await resolve_review_identity(PID, repo_id)
    assert identity["repo_name"] == expected
