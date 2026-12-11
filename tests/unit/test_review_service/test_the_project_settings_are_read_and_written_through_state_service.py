"""review-service reads a project's settings, and writes ONE section of them (ADR-165).

State-service owns the blob (ADR-035); review-service owns the meaning of its ``review``
section. So the adapter reads the whole blob and writes only its own section through
`UpdateProjectSettings`, whose top-level merge replaces that section and leaves every
other feature's alone.

The fixtures are the real messages (`GetProjectResponse`, `Project`), not dictionaries:
a fake that returned "convenient" shapes would agree with an adapter that is wrong
about the wire, and the first live call would be the one to disagree.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    GetProjectResponse,
    Project,
    UpdateProjectSettingsRequest,
    UpdateProjectSettingsResponse,
)
from ai_council_shared.resilience import get_all_breakers
from grpclib import GRPCError
from grpclib.const import Status
from review_service.project_settings import ProjectNotFoundError, StateProjectSettings


class _State:
    """The two state-service RPCs the adapter calls, answering with real messages."""

    def __init__(self, settings_json: str = "", *, missing: bool = False) -> None:
        self.settings_json = settings_json
        self.missing = missing
        self.updates: list[UpdateProjectSettingsRequest] = []
        self.reads = 0

    async def get_project(self, request: GetProjectRequest) -> GetProjectResponse:
        self.reads += 1
        if self.missing:
            raise GRPCError(Status.NOT_FOUND, f"Project not found: {request.id}")
        return GetProjectResponse(project=Project(id=request.id, settings_json=self.settings_json))

    async def update_project_settings(
        self, request: UpdateProjectSettingsRequest,
    ) -> UpdateProjectSettingsResponse:
        if self.missing:
            raise GRPCError(Status.NOT_FOUND, f"Project not found: {request.project_id}")
        self.updates.append(request)
        merged = {**json.loads(self.settings_json or "{}"), **json.loads(request.settings_json)}
        self.settings_json = json.dumps(merged)
        return UpdateProjectSettingsResponse(
            project=Project(id=request.project_id, settings_json=self.settings_json),
        )


def _close_the_breaker() -> None:
    breaker = get_all_breakers().get("review.state")
    if breaker is not None:
        breaker.close()


@pytest.fixture(autouse=True)
def _fresh_breaker() -> Any:  # noqa: ANN401
    """The breaker is process-wide: another test's failures must not open it here."""
    _close_the_breaker()
    yield
    _close_the_breaker()


@pytest.mark.asyncio
async def test_the_whole_blob_is_read() -> None:
    state = _State(json.dumps({"review": {"model": "claude-opus-5"}, "precommit": {"x": 1}}))

    blob = await StateProjectSettings(state).read("p1")  # type: ignore[arg-type]

    assert blob == {"review": {"model": "claude-opus-5"}, "precommit": {"x": 1}}


@pytest.mark.asyncio
async def test_a_project_with_no_settings_reads_as_an_empty_blob() -> None:
    assert await StateProjectSettings(_State("")).read("p1") == {}  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_settings_that_are_not_an_object_are_named() -> None:
    with pytest.raises(ValueError, match="not a JSON object"):
        await StateProjectSettings(_State("[1, 2]")).read("p1")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_writing_sends_only_its_own_section() -> None:
    """The top-level merge replaces the named section; sending the whole blob back
    would overwrite whatever another feature saved since it was read."""
    state = _State(json.dumps({"precommit": {"lint_command": "ruff"}}))

    after = await StateProjectSettings(state).write_section(  # type: ignore[arg-type]
        "p1", "review", {"model": "claude-sonnet-5", "language": "ru"},
    )

    assert [json.loads(u.settings_json) for u in state.updates] == [
        {"review": {"model": "claude-sonnet-5", "language": "ru"}},
    ]
    assert after == {
        "precommit": {"lint_command": "ruff"},
        "review": {"model": "claude-sonnet-5", "language": "ru"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["read", "write"])
async def test_a_missing_project_is_named_and_does_not_open_the_breaker(call: str) -> None:
    """NOT_FOUND is the peer answering correctly. Converted to `ProjectNotFoundError` INSIDE
    the breaker it would count against state-service, and six mistyped ids would cut
    every project's review off for thirty seconds."""
    missing = StateProjectSettings(_State(missing=True))  # type: ignore[arg-type]

    for _ in range(8):
        with pytest.raises(ProjectNotFoundError, match="p-gone"):
            if call == "read":
                await missing.read("p-gone")
            else:
                await missing.write_section("p-gone", "review", {"model": "m", "language": "en"})

    alive = _State(json.dumps({"review": {"language": "de"}}))
    assert await StateProjectSettings(alive).read("p1") == {"review": {"language": "de"}}  # type: ignore[arg-type]
