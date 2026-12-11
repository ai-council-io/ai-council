"""Tests for the ``resolve_analyze_input`` activity (late resolve).

The whole point of this activity is TIMING: it reads the project row when the
queue is about to START the analysis, not when the request was enqueued. The
2026-07-09 incident happened because ``servicer.start_analysis`` snapshotted
``project.repositories`` up front: a run that had been queued with 13 repos
won the race, and ``prepare_project_root._cleanup_stale_entries`` then deleted
the clones + graph data of the 13 repositories added in the meantime — while
reporting ``completed``.

It is also the single source of truth that replaces three drifted copies of
the same construction (servicer, nightly sweep, main-poll sweep).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetProjectResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    Project as ProtoProject,
)
from ai_council_proto.ai_council.state.v1 import (
    Repository as ProtoRepository,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from orchestrator_service.activities.resolve_analyze_input import (
    resolve_analyze_input,
)
from orchestrator_service.analysis_request import AnalysisRequestSpec

from tests.unit.grpc_stub_seam import fake_create_stub

_MODULE = "orchestrator_service.activities.resolve_analyze_input"


def _repo(name: str, provider: str = "gitlab") -> ProtoRepository:
    return ProtoRepository(
        id=f"repo-{name}",
        name=name,
        provider=provider,
        canonical_url=f"https://gl.example/{name}.git",
        default_branch="develop",
        provider_repo_id=f"pid-{name}",
        description=f"{name} service",
    )


def _project(**overrides: object) -> ProtoProject:
    defaults: dict[str, object] = {
        "id": "proj-1",
        "name": "VOICEBOT",
        "path": "/projects/voicebot",
        "languages": ["Python", "TypeScript"],
        "provider": "gitlab",
        "canonical_url": "https://gl.example/voicebot.git",
        "default_branch": "develop",
        "owner_id": "owner-1",
        "provider_project_id": "gl-42",
        "last_polled_sha": "deadbeef",
        "company_id": "co-1",
        "repositories": [_repo("api_gateway"), _repo("billing")],
    }
    defaults.update(overrides)
    return ProtoProject(**defaults)  # type: ignore[arg-type]


def _patch_state(response: object):  # noqa: ANN202 — test helper
    stub = MagicMock()
    if isinstance(response, BaseException):
        stub.get_project = AsyncMock(side_effect=response)
    else:
        stub.get_project = AsyncMock(return_value=response)
    return (
        patch(
            f"{_MODULE}.create_stub",
            side_effect=fake_create_stub(StateServiceStub=stub),
        ),
        stub,
    )


def _spec(**overrides: object) -> AnalysisRequestSpec:
    defaults: dict[str, object] = {
        "project_id": "proj-1",
        "job_id": "job-1",
        "request_key": "job-1",
        "mode": "full",
    }
    defaults.update(overrides)
    return AnalysisRequestSpec(**defaults)  # type: ignore[arg-type]


@pytest.mark.asyncio
class TestResolveAnalyzeInput:
    async def test_reads_repository_set_at_call_time(self) -> None:
        """The repo set comes from the row read NOW, not from the request."""
        p_stub, _ = _patch_state(GetProjectResponse(project=_project()))
        with p_stub:
            resolved = await resolve_analyze_input(_spec())

        assert resolved.error == ""
        assert resolved.project_gone is False
        inp = resolved.input
        assert inp.repos_resolved is True
        assert [r.name for r in inp.repos] == ["api_gateway", "billing"]
        assert [r.branch for r in inp.repos] == ["develop", "develop"]
        assert [r.provider_repo_id for r in inp.repos] == ["pid-api_gateway", "pid-billing"]

    async def test_zero_repo_project_still_marks_resolved(self) -> None:
        """``repos_resolved`` must distinguish "no repos" from "never read"."""
        p_stub, _ = _patch_state(
            GetProjectResponse(project=_project(repositories=[])),
        )
        with p_stub:
            resolved = await resolve_analyze_input(_spec())

        assert resolved.input.repos == []
        assert resolved.input.repos_resolved is True

    async def test_local_repo_provider_defaults(self) -> None:
        local = ProtoRepository(id="r", name="web", provider="", local_path="/p/web")
        p_stub, _ = _patch_state(
            GetProjectResponse(project=_project(repositories=[local])),
        )
        with p_stub:
            resolved = await resolve_analyze_input(_spec())

        repo = resolved.input.repos[0]
        assert repo.provider == "local"
        assert repo.branch == "main"  # empty default_branch falls back
        assert repo.local_path == "/p/web"

    async def test_clone_identity_prefers_owner(self) -> None:
        p_stub, _ = _patch_state(GetProjectResponse(project=_project()))
        with p_stub:
            resolved = await resolve_analyze_input(
                _spec(requester_user_id="requester-9"),
            )

        assert resolved.input.clone_user_id == "owner-1"
        assert resolved.input.fallback_clone_user_id == "requester-9"

    async def test_requester_used_when_project_has_no_owner(self) -> None:
        p_stub, _ = _patch_state(
            GetProjectResponse(project=_project(owner_id="")),
        )
        with p_stub:
            resolved = await resolve_analyze_input(
                _spec(requester_user_id="requester-9"),
            )

        assert resolved.input.clone_user_id == "requester-9"
        # No fallback: it would be the same identity.
        assert resolved.input.fallback_clone_user_id == ""

    async def test_sweep_has_no_requester_and_no_fallback(self) -> None:
        p_stub, _ = _patch_state(GetProjectResponse(project=_project()))
        with p_stub:
            resolved = await resolve_analyze_input(_spec())

        assert resolved.input.clone_user_id == "owner-1"
        assert resolved.input.fallback_clone_user_id == ""

    async def test_pinned_commit_sha_wins_over_watermark(self) -> None:
        """The poll sweep pins the head it observed; do not override it."""
        p_stub, _ = _patch_state(GetProjectResponse(project=_project()))
        with p_stub:
            resolved = await resolve_analyze_input(
                _spec(mode="hot", commit_sha="cafebabe"),
            )

        assert resolved.input.commit_sha == "cafebabe"
        assert resolved.input.mode == "hot"

    async def test_falls_back_to_last_polled_sha(self) -> None:
        p_stub, _ = _patch_state(GetProjectResponse(project=_project()))
        with p_stub:
            resolved = await resolve_analyze_input(_spec())

        assert resolved.input.commit_sha == "deadbeef"

    async def test_no_watermark_yields_none(self) -> None:
        p_stub, _ = _patch_state(
            GetProjectResponse(project=_project(last_polled_sha="")),
        )
        with p_stub:
            resolved = await resolve_analyze_input(_spec())

        assert resolved.input.commit_sha is None

    async def test_operator_set_languages_are_carried(self) -> None:
        """Lowercased and passed through so the workflow skips autodetect.

        The nightly sweep used to drop them for forge projects, letting
        ``detect_and_persist_languages`` overwrite an operator's explicit list
        (``analyze_project.py`` gates autodetect on an EMPTY list).
        """
        p_stub, _ = _patch_state(GetProjectResponse(project=_project()))
        with p_stub:
            resolved = await resolve_analyze_input(_spec())

        assert resolved.input.languages == ["python", "typescript"]

    async def test_spec_fields_are_carried(self) -> None:
        p_stub, _ = _patch_state(GetProjectResponse(project=_project()))
        with p_stub:
            resolved = await resolve_analyze_input(
                _spec(job_id="job-7", layers=["L1"], changed_files=["a.py"]),
            )

        inp = resolved.input
        assert inp.job_id == "job-7"
        assert inp.layers == ["L1"]
        assert inp.changed_files == ["a.py"]
        assert inp.company_id == "co-1"
        assert inp.project_name == "VOICEBOT"
        assert inp.provider == "gitlab"
        assert inp.provider_project_id == "gl-42"

    async def test_project_deleted_while_queued(self) -> None:
        """A queued job whose project vanished must FAIL, never hang PENDING."""
        p_stub, _ = _patch_state(
            GRPCError(GRPCStatus.NOT_FOUND, "no such project"),
        )
        with p_stub:
            resolved = await resolve_analyze_input(_spec())

        assert resolved.project_gone is True
        assert "deleted" in resolved.error.lower() or "not found" in resolved.error.lower()

    async def test_transient_state_failure_is_error_not_project_gone(self) -> None:
        """A state-service blip must be retryable, not mistaken for deletion."""
        p_stub, _ = _patch_state(RuntimeError("channel down"))
        with p_stub, pytest.raises(RuntimeError):
            await resolve_analyze_input(_spec())
