"""AF-383: `/telemetry/*` says which tenant lens was applied to it.

AF-85 decided the lens and left the screen silent about it. A platform admin
switches company on MCP Live, nothing changes, and nothing explains why — which
is the class this project already forbids one layer down: *an inability of the
filter reaches the reader as a fact about the subject*. Here it is the mirror
image, and no better: a CAPABILITY nobody is told about.

## Why a route rather than a client-side guess

The UI could compute the label from the caller's role. It must not: "may this
caller span tenants" already has ONE definition (`may_list_across_companies`),
and `_tenant_scope`'s own docstring records that an inline `user_role == "admin"`
copy of it was removed for being a second thing that can drift. A label derived
from a second copy would eventually name a lens the panels did not apply — a
caption that is confidently wrong is worse than none, because the reader stops
checking.

So the route reports the scope OBJECT `_tenant_scope` resolved. Not "what the
lens would be": the same function, on the same request, is what the six panels
of this page pass to telemetry-service.

## What this gate does NOT cover

`/telemetry/knowledge-access` (AF-86). It carries a DIFFERENT warrant — one
project authorised through `enforce_project_permission`, that project's rows read
whole — so its wide lens means "all of this project", not "the whole
installation", and a caption saying otherwise would be false. It is on the
project's Knowledge page, not on this screen. Named here so the next reader does
not extend the label to it by analogy.
"""

from __future__ import annotations

import ast
import pathlib
from unittest.mock import MagicMock

import pytest
from api_gateway.routes.telemetry import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

_ROUTE_MODULE = (
    pathlib.Path(__file__).resolve().parents[4]
    / "services" / "api-gateway" / "src" / "api_gateway" / "routes" / "telemetry.py"
)


def _make_app(*, role: str, company_id: str) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = MagicMock()

    @app.middleware("http")
    async def _auth(request, call_next):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN202
        request.state.user_id = "caller"
        request.state.user_role = role
        request.state.company_id = company_id
        return await call_next(request)

    app.include_router(router)
    return app


async def _lens(*, role: str, company_id: str) -> dict[str, object]:
    app = _make_app(role=role, company_id=company_id)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.get("/api/v1/telemetry/scope")
    assert response.status_code == 200, response.text
    return response.json()


class TestTheScreenNamesItsLens:
    @pytest.mark.asyncio
    async def test_a_platform_admin_is_told_the_view_spans_the_installation(self) -> None:
        body = await _lens(role="admin", company_id="co-1")
        assert body["lens"] == "installation"
        # No company is named, and that is the point: naming one would suggest the
        # switcher had an effect here. It has none for this role, by decision.
        assert body["company_id"] is None

    @pytest.mark.asyncio
    async def test_a_member_is_told_which_company_they_are_seeing(self) -> None:
        body = await _lens(role="member", company_id="co-9")
        assert body["lens"] == "company"
        assert body["company_id"] == "co-9"

    @pytest.mark.asyncio
    async def test_a_member_with_no_active_company_is_told_it_was_refused(self) -> None:
        """The fail-closed case, and the one most in need of a caption.

        Every panel answers empty here. Without a word beside them, empty reads
        as "this installation has no telemetry" — a failure handed to the reader
        as a fact, which is exactly the inversion the empty-result rule exists to
        stop.
        """
        body = await _lens(role="member", company_id="")
        assert body["lens"] == "refused"
        assert body["company_id"] is None

    @pytest.mark.asyncio
    async def test_the_three_answers_differ(self) -> None:
        """The control, and it is not ceremony.

        Three captions that read the same in all three situations would satisfy
        every assertion above taken singly while telling the reader nothing —
        an instrument that cannot answer differently is not an instrument. This
        is the shape a peer session hit on AF-378, where a saturated median made
        an hour of numbers meaningless.
        """
        lenses = {
            (await _lens(role="admin", company_id="co-1"))["lens"],
            (await _lens(role="member", company_id="co-9"))["lens"],
            (await _lens(role="member", company_id=""))["lens"],
        }
        assert len(lenses) == 3, f"the caption cannot tell the three cases apart: {lenses}"


class TestTheLabelIsNotASecondCopyOfTheAuthorityRule:
    """The structural half: the caption must READ the lens, never re-decide it."""

    @staticmethod
    def _scope_route() -> ast.AST:
        tree = ast.parse(_ROUTE_MODULE.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef) and any(
                isinstance(d, ast.Call)
                and getattr(d.func, "attr", "") == "get"
                and d.args
                and isinstance(d.args[0], ast.Constant)
                and d.args[0].value == "/scope"
                for d in node.decorator_list
            ):
                return node
        pytest.fail("no route serves GET /scope — the caption has no producer")

    def _calls(self, fn: ast.AST, name: str) -> bool:
        return any(
            isinstance(n, ast.Call)
            and (getattr(n.func, "id", None) or getattr(n.func, "attr", None)) == name
            for n in ast.walk(fn)
        )

    def test_it_resolves_the_lens_through_the_same_helper_the_panels_use(self) -> None:
        assert self._calls(self._scope_route(), "_tenant_scope"), (
            "the /scope route does not call `_tenant_scope`, so what it reports is not "
            "what the panels applied — two answers to one question, which is how the "
            'inline `user_role == "admin"` copy drifted before AF-85'
        )

    def test_it_does_not_re_ask_the_authority_question(self) -> None:
        assert not self._calls(self._scope_route(), "may_list_across_companies"), (
            "the /scope route re-decides 'may this caller span tenants' instead of "
            "reading the scope `_tenant_scope` already resolved. That is a second copy "
            "of one authority rule, and two copies are two things that can drift"
        )
