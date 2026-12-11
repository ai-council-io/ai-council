"""The knowledge reviewer's token reads and changes nothing, and the gateway is what holds it
(ADR-195, KC-2.4, R-KR-40).

The reviewer is a model handed a token through its MCP config. A tool it is not given is refused
by the CLI's permission mode — but the CLI is the reviewer's own command line, and R-KR-40 asks
for the prohibition to be held where the model cannot reach: here. Three refusals, each on a road
the next one does not cover:

- **by method** — every request but GET/HEAD/OPTIONS, except the declared reading POSTs. It needs
  no route to have asked the right question: a write route that checks no permission at all is
  refused by it too;
- **by permission** — every action but ``view``, wherever a route asks. It covers a GET whose
  route demands more than reading;
- **no platform admin** — a read-only token never takes the bypass that skips both.

And the token's line: ``session-branch`` answers ``reads_branch`` before the memo, so every
reading tool of the reviewer sees the line it judges; an observation of a branch from such a
token is not recorded, because it has measured no tree.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import jwt
import pytest
from api_gateway import dependencies
from api_gateway.middleware import auth as auth_middleware
from api_gateway.middleware.auth import READ_ONLY_POST_PATHS, AuthMiddleware
from api_gateway.reader_at import ReaderAt
from api_gateway.routes import conventions
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.requirement("R-KR-40")

JWT_SECRET = "test-secret-key-for-unit-tests-32bytes!"


def _token(**claims: object) -> str:
    now = int(time.time())
    payload: dict[str, object] = {
        "sub": "owner-1", "type": "session", "role": "user", "company_id": "c-1",
        "iat": now, "exp": now + 600, **claims,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def _reader() -> str:
    """A fresh reviewer token per call.

    Minted when it is USED, never at import: these tokens live ten minutes, and a module-level
    constant is signed at collection time — so every case here answered 401 whenever an earlier
    suite in the same run took longer than that. Measured 2026-10-15: 14 failures after a
    17-minute neighbour, 19 after 42 minutes, and all of them green when the file runs alone,
    which is the shape that reads as "someone else broke it".
    """
    return _token(read_only=True, reads_branch="feat/x", job="knowledge_review")


def _writer() -> str:
    """An ordinary token, minted at the moment of use for the same reason."""
    return _token()


def _app() -> FastAPI:
    """Every verb on a write-shaped path, plus each declared reading POST, behind the middleware.

    The routes check nothing themselves: what reaches them got past the middleware, which is the
    subject. A route answering 200 to the reader would be a write the gateway let through.
    """
    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    def _echo(request: Request) -> dict[str, Any]:
        s = request.state
        return {"read_only": s.read_only, "reads_branch": s.reads_branch, "user_id": s.user_id}

    path = "/api/v1/projects/p-1/knowledge"
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        app.add_api_route(path, _echo, methods=[method])
    for reading in READ_ONLY_POST_PATHS:
        app.add_api_route(reading, _echo, methods=["POST"])
    app.state.grpc_pool = MagicMock()
    return app


@pytest.fixture
def settings_patch() -> Any:  # noqa: ANN401
    with patch("api_gateway.middleware.auth.settings") as mock:
        mock.jwt_secret = JWT_SECRET
        mock.jwt_algorithm = "HS256"
        yield mock


async def _call(method: str, path: str, token: str) -> tuple[int, dict[str, Any]]:
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as client:
        response = await client.request(
            method, path, headers={"Authorization": f"Bearer {token}"},
        )
    return response.status_code, response.json()


class TestByMethod:
    async def test_a_reader_reads(self, settings_patch: Any) -> None:  # noqa: ARG002, ANN401
        status, body = await _call("GET", "/api/v1/projects/p-1/knowledge", _reader())

        assert status == 200
        assert body == {"read_only": True, "reads_branch": "feat/x", "user_id": "owner-1"}

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    async def test_a_reader_is_refused_every_write_before_any_route_runs(
        self, settings_patch: Any, method: str,  # noqa: ARG002, ANN401
    ) -> None:
        status, body = await _call(method, "/api/v1/projects/p-1/knowledge", _reader())

        assert status == 403
        assert method in body["detail"] and "reads only" in body["detail"]

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    async def test_the_same_write_from_an_ordinary_token_reaches_its_route(
        self, settings_patch: Any, method: str,  # noqa: ARG002, ANN401
    ) -> None:
        """The control: the refusal is the claim's, not the verb's."""
        status, body = await _call(method, "/api/v1/projects/p-1/knowledge", _writer())

        assert status == 200
        assert body["read_only"] is False

    @pytest.mark.parametrize("path", sorted(READ_ONLY_POST_PATHS))
    async def test_a_declared_reading_post_is_open_to_a_reader(
        self, settings_patch: Any, path: str,  # noqa: ARG002, ANN401
    ) -> None:
        status, _ = await _call("POST", path, _reader())

        assert status == 200


async def test_an_api_key_is_never_read_only() -> None:
    """A person's ``aic_`` key carries no claims: stamped explicitly, so no route guesses."""
    resp = MagicMock(valid=True, company_id="c-1", error_detail="")
    resp.user.id, resp.user.email, resp.user.role, resp.user.settings_json = "u-1", "", "user", "{}"
    app = _app()

    async def _validate(*_args: object, **_kwargs: object) -> Any:  # noqa: ANN401
        return resp

    app.state.grpc_pool.state.validate_api_key = _validate
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.post(
            "/api/v1/projects/p-1/knowledge", headers={"Authorization": "Bearer aic_x"},
        )

    assert response.status_code == 200
    assert (response.json()["read_only"], response.json()["reads_branch"]) == (False, "")


class _Cache:
    """The permission cache, recording what it was asked and allowing all of it."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    async def check(self, _pool: object, **kwargs: Any) -> bool:  # noqa: ANN401
        self.asked.append((kwargs["feature"], kwargs["action"]))
        return True


def _request(*, read_only: bool, role: str = "user") -> Any:  # noqa: ANN401
    return SimpleNamespace(
        state=SimpleNamespace(
            read_only=read_only, user_role=role, user_id="owner-1", company_id="c-1",
        ),
        app=SimpleNamespace(state=SimpleNamespace(grpc_pool=object())),
    )


_PROJECT = SimpleNamespace(id="p-1", company_id="c-1", owner_id="owner-1")


class TestByPermission:
    @pytest.fixture
    def cache(self, monkeypatch: pytest.MonkeyPatch) -> _Cache:
        fake = _Cache()
        monkeypatch.setattr(dependencies, "permission_cache", fake)
        return fake

    async def test_a_reader_may_view(self, cache: _Cache) -> None:
        await dependencies.authorize_project_permission(
            _request(read_only=True), _PROJECT, feature="knowledge", action="view",  # type: ignore[arg-type]
        )

        assert cache.asked == [("knowledge", "view")]

    @pytest.mark.parametrize("action", ["edit", "delete", "manage", "run", "export"])
    async def test_a_reader_is_refused_every_other_action_before_the_cache_is_asked(
        self, cache: _Cache, action: str,
    ) -> None:
        with pytest.raises(HTTPException) as refused:
            await dependencies.authorize_project_permission(
                _request(read_only=True), _PROJECT, feature="knowledge", action=action,  # type: ignore[arg-type]
            )

        assert refused.value.status_code == 403
        assert cache.asked == []

    async def test_an_owner_without_the_claim_is_asked_about_an_edit(self, cache: _Cache) -> None:
        """The control: the owner bypass is the cache's business, and an ordinary owner gets it."""
        await dependencies.authorize_project_permission(
            _request(read_only=False), _PROJECT, feature="knowledge", action="edit",  # type: ignore[arg-type]
        )

        assert cache.asked == [("knowledge", "edit")]

    async def test_a_non_project_permission_is_held_the_same_way(self, cache: _Cache) -> None:
        with pytest.raises(HTTPException) as refused:
            await dependencies.enforce_permission(
                _request(read_only=True), resource_type="settings", feature="settings",  # type: ignore[arg-type]
                action="edit",
            )

        assert refused.value.status_code == 403
        assert cache.asked == []


def test_a_read_only_token_is_never_a_platform_admin() -> None:
    """Whatever role it was minted with: the admin bypass skips every check above."""
    assert dependencies._is_platform_admin(_request(read_only=True, role="admin")) is False  # type: ignore[arg-type]
    assert dependencies._is_platform_admin(_request(read_only=False, role="admin")) is True  # type: ignore[arg-type]


async def test_session_branch_answers_the_line_the_token_reads_as(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before the memo — a reading another tree left behind must not become the reviewer's line."""

    async def _must_not_be_called(*_args: object, **_kwargs: object) -> Any:  # noqa: ANN401
        msg = "a token that names its line must be answered without reading the memo"
        raise AssertionError(msg)

    for reader in ("recall", "recall_project", "recall_tree", "recall_session_tree"):
        monkeypatch.setattr(conventions.branch_memo, reader, _must_not_be_called)
    request = SimpleNamespace(
        state=SimpleNamespace(treeless=False, read_only=True, reads_branch="feat/x", user_id="o"),
    )

    answer = await conventions.get_session_branch(request, "p-1", session_id="s-1")  # type: ignore[arg-type]

    assert (answer["branch"], answer["source"]) == ("feat/x", "token")


async def test_a_read_only_token_records_no_branch_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written: list[str] = []

    async def _remember(*args: object, **_kwargs: object) -> None:
        reader = args[2]
        assert isinstance(reader, ReaderAt)
        written.append(reader.branch)

    monkeypatch.setattr(conventions.branch_memo, "remember", _remember)

    conventions._remember_session_branch(
        "p-1", ReaderAt(branch="master"), "s-1", "tree", user_id="owner-1", read_only=True,
    )
    conventions._remember_session_branch(
        "p-1", ReaderAt(branch="develop"), "s-2", "tree", user_id="owner-1",
    )
    await asyncio.sleep(0)

    assert written == ["develop"], "only the ordinary caller's reading is a measurement"


def test_the_reading_posts_are_declared_where_the_refusal_lives() -> None:
    """The exemption list is the middleware's own, and names the three reading POSTs."""
    reading = {"/api/v1/brief-me-on", "/api/v1/check-conventions", "/api/v1/find-similar"}

    assert set(auth_middleware.READ_ONLY_POST_PATHS) == reading
