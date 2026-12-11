"""Every route that answers with a project answers with the WHOLE project — through one projection.

Measured on Keycloak, 2026-09-23 (`knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, defect 6):

    POST /api/v1/projects {"repository_url": "/projects/keycloak"}  ->  201  "repositories": []
    GET  /api/v1/projects/<id>                                      ->       "repositories": [ … ]

`create_project` built its answer as a dict literal and simply did not set `repositories` — nor
`settings`, `current_branch`, `last_batch_sha`, `last_batch_at`, `mr_watch_enabled_at`. The schema
DECLARES every one of them, so pydantic filled each with its default and the empty list read as a
fact about the project. The caller, believing it, added the repository a second time.

That is a shape neither existing gate can see:

* `test_every_project_field_is_declared_or_classified.py` asks whether the SCHEMA names each proto
  field — it did;
* `response_fidelity` names a key the handler returned and the schema dropped — nothing was
  returned, so nothing was dropped.

The field is declared and never assigned (`knowledge/decision/b45efea099cd41d0937da0467ccae0cc`). So
this gate compares VALUES, from the producer's side: a `Project` whose every field — enumerated from
`dataclasses.fields`, never from a list typed here — carries a distinguishable value, and an answer
that must carry all of them. `list_projects` had its own copy of the same dict and the same class of
loss (`settings`, `mr_watch_enabled_at`, `description`); the single-project routes shared one mapper
that hard-coded `description: None` and invented a `status` nothing produces.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import textwrap
import typing
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import betterproto
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    CreateProjectResponse,
    ListProjectsResponse,
    Project,
    Repository,
)
from api_gateway.extension import GatewayExtension
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.response_fidelity import _api_routes
from api_gateway.routes.projects import _project_to_response, router
from api_gateway.schemas.projects import ProjectResponse
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

#: Values a field cannot take arbitrarily: the schema validates them.
_CONSTRAINED: dict[str, Any] = {
    "provider": "gitlab",
    "settings_json": '{"precommit": {"lint_command": "make lint"}}',
    # ProjectPurge.kind: the answer declares the two kinds state-service writes.
    "kind": "delete",
}

#: Proto fields the gateway deliberately does not send (classified, with the reason, in
#: `test_every_project_field_is_declared_or_classified.py`) — they have no answer to check.
_NOT_SENT = {"local_clone_path", "created_at", "updated_at"}


def _filled(message_cls: type, tag: str) -> Any:
    """An instance of `message_cls` with EVERY field set to a value no default could produce."""
    hints = typing.get_type_hints(message_cls)
    message = message_cls()
    for index, field in enumerate(dataclasses.fields(message_cls)):
        default = getattr(message, field.name)
        if field.name in _CONSTRAINED:
            value: Any = _CONSTRAINED[field.name]
        elif isinstance(default, str):
            value = f"{tag}-{field.name}"
        elif isinstance(default, bool):
            value = True
        elif isinstance(default, int):
            value = 1_700_000_000 + index
        elif isinstance(default, Timestamp):
            value = Timestamp(seconds=1_700_000_000 + index)
        elif isinstance(default, betterproto.Message):
            # A nested message (the purge, the last clear): filled the same way, all the way down.
            value = _filled(type(default), f"{tag}-{field.name}")
        elif isinstance(default, list):
            (element,) = typing.get_args(hints[field.name])
            value = [_filled(element, f"{tag}-{field.name}")] if element is not str else [
                f"{tag}-{field.name}",
            ]
        else:
            msg = f"no filler for {message_cls.__name__}.{field.name} ({type(default).__name__})"
            raise AssertionError(msg)
        setattr(message, field.name, value)
    return message


def _full_project() -> Project:
    project = _filled(Project, "p")
    assert isinstance(project.repositories[0], Repository)
    return project


def _whole(project: Project) -> dict[str, Any]:
    return ProjectResponse.model_validate(_project_to_response(project)).model_dump(mode="json")


# ---------------------------------------------------------------------------
# The projection itself carries every field
# ---------------------------------------------------------------------------


def test_the_projection_leaves_no_declared_field_at_its_default() -> None:
    """Every field of `ProjectResponse` has a source, and every source is filled — so a field at
    its schema default was declared and never assigned, the D6 shape."""
    answer = _whole(_full_project())
    defaults = {
        name: field.get_default(call_default_factory=True)
        for name, field in ProjectResponse.model_fields.items()
    }
    left_at_default = sorted(name for name in answer if answer[name] == defaults[name])
    assert left_at_default == [], f"declared on ProjectResponse, never assigned: {left_at_default}"


def test_every_sent_proto_field_is_answered_by_value() -> None:
    """The value, not the key: a field that crosses must carry what the producer stored."""
    project = _full_project()
    answer = _whole(project)
    renamed = {"path": "repository_url", "settings_json": "settings"}
    for field in dataclasses.fields(Project):
        if field.name in _NOT_SENT:
            continue
        key = renamed.get(field.name, field.name)
        assert key in answer, f"Project.{field.name} has no answer field {key!r}"
        stored = getattr(project, field.name)
        if isinstance(stored, str) and field.name not in _CONSTRAINED:
            assert answer[key] == stored, f"{key}: stored {stored!r}, answered {answer[key]!r}"
    assert answer["description"] == project.description
    assert answer["repositories"][0]["id"] == project.repositories[0].id
    assert answer["purge"]["error"] == project.purge.error
    assert answer["last_clear"]["nodes_kept_authored"] == project.last_clear.nodes_kept_authored
    assert answer["settings"] == {"precommit": {"lint_command": "make lint"}}


def test_the_projection_invents_nothing() -> None:
    """Every answer field has a producer: `status` was a constant ("active" here, "created" on
    create) that no service stored, and a card read it as the project's analysis state."""
    assert "status" not in ProjectResponse.model_fields


# ---------------------------------------------------------------------------
# Every route that answers with a project goes through that projection
# ---------------------------------------------------------------------------


def _answers_projects(model: object) -> bool:
    if model is ProjectResponse:
        return True
    fields = getattr(model, "model_fields", {})
    return any(
        ProjectResponse in typing.get_args(field.annotation) for field in fields.values()
    )


def _project_routes() -> list[Any]:
    from api_gateway.main import create_app

    return [r for r in _api_routes(create_app()) if _answers_projects(r.response_model)]


def test_the_walk_finds_the_project_routes() -> None:
    """Seven today: create, list, get, settings, forge-link, owner, move. A walk that lost a router
    would certify every route it cannot see."""
    paths = {(sorted(r.methods)[0], r.path) for r in _project_routes()}
    assert len(paths) >= 7, paths
    assert ("POST", "/api/v1/projects") in paths
    assert ("GET", "/api/v1/projects") in paths


def _hand_projection_keys(fn: Any) -> list[str]:
    """Keys of any dict literal in a `return` that names a `ProjectResponse` field.

    A dict built by hand in a project route is how create and list lost six fields: the schema
    declared them, the literal did not set them.
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    fields = set(ProjectResponse.model_fields)
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        for inner in ast.walk(node.value):
            if isinstance(inner, ast.Dict):
                found += [
                    k.value for k in inner.keys
                    if isinstance(k, ast.Constant) and k.value in fields
                ]
    return found


def _calls_the_projection(fn: Any) -> bool:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == "_project_to_response"
        for node in ast.walk(tree)
    )


@pytest.mark.parametrize(
    "route", _project_routes(), ids=lambda r: f"{sorted(r.methods)[0]} {r.path}",
)
def test_a_project_route_answers_through_the_one_projection(route: Any) -> None:
    fn = inspect.unwrap(route.endpoint)
    assert _calls_the_projection(fn), f"{fn.__name__} does not build its answer with _project_to_response"
    assert _hand_projection_keys(fn) == [], (
        f"{fn.__name__} builds a project answer by hand ({_hand_projection_keys(fn)}) — "
        "every field it forgets reads as the schema default"
    )


# ---------------------------------------------------------------------------
# Executed: the two routes that used to build their answer by hand
# ---------------------------------------------------------------------------


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> tuple[FastAPI, Project]:
    stub_permissions(monkeypatch, allow=[("project_create", "disk")], is_company_manager=True)
    project = _full_project()
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.state = AsyncMock()
    pool.state.create_project = AsyncMock(return_value=CreateProjectResponse(project=project))
    pool.state.list_projects = AsyncMock(return_value=ListProjectsResponse(projects=[project]))
    pool.graph = AsyncMock()
    app.state.grpc_pool = pool
    app.state.extension = GatewayExtension()

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:
        request.state.user_id = "u-1"
        request.state.user_role = "user"
        request.state.company_id = project.company_id
        return await call_next(request)

    app.include_router(router)
    return app, project


@pytest.mark.asyncio
async def test_create_answers_the_whole_project(app: tuple[FastAPI, Project]) -> None:
    application, project = app
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://t") as c:
        resp = await c.post(
            "/api/v1/projects",
            json={"name": "keycloak", "repository_url": "/projects/keycloak", "description": "d"},
        )
    assert resp.status_code == 201, resp.text
    assert resp.json() == _whole(project), "create must answer what get would"


@pytest.mark.asyncio
async def test_create_forwards_the_description(app: tuple[FastAPI, Project]) -> None:
    """The dialog's description was echoed back from the REQUEST and never stored."""
    application, _ = app
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://t") as c:
        await c.post("/api/v1/projects", json={"name": "k", "description": "the SSO server"})
    sent = application.state.grpc_pool.state.create_project.call_args.args[0]
    assert sent.description == "the SSO server"


@pytest.mark.asyncio
async def test_the_listing_answers_the_whole_project(app: tuple[FastAPI, Project]) -> None:
    application, project = app
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://t") as c:
        resp = await c.get("/api/v1/projects")
    assert resp.status_code == 200, resp.text
    assert resp.json()["projects"] == [_whole(project)]
