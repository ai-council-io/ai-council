"""What a paid build adds to api-gateway: the gateway's extension contract (ADR-230).

`main.create_app` takes the extension the build ships —
`ai_council_shared.extensions.load_extension("api_gateway", GatewayExtension)` — and puts it on
`app.state.extension`. The methods of this class are the open gateway: it adds no middleware,
no route and no peer, serves nothing before sign-in, and refuses no company its work and no task
socket. A paid extension subclasses it.

What this does not do: reach a route on its own. A route asks `installed_extension`, which reads
`app.state.extension`; an app built without `create_app` (a test's) has none until it is set.
"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import FastAPI
from starlette.requests import HTTPConnection


class SocketRefused(Exception):  # noqa: N818 — a refusal, not an error of the gateway
    """The extension refuses a task socket; the handler closes it with ``code`` and ``reason``."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


class GatewayExtension:
    """The open gateway: every method adds nothing and refuses nothing."""

    def install(self, app: FastAPI) -> None:
        """Add the extension's middleware and routes.

        Called once, after authentication is added and before CORS, so a middleware added here
        runs before authentication and its answers still carry CORS headers.
        """
        del app

    def public_paths(self) -> frozenset[str]:
        """The paths the extension serves to a caller who has not signed in."""
        return frozenset()

    def grpc_services(self) -> Mapping[str, str]:
        """The peers the extension's routes call, by name: ``{name: host:port}``.

        `main.lifespan` opens them in the gateway's pool beside its own, so a route reaches one
        with ``pool.stub(name, StubClass)``. A name the open pool already has is refused.
        """
        return {}

    async def admit_company_work(self, company_id: str) -> None:
        """Refuse, with an ``HTTPException``, new work of the company: a project, an analysis."""
        del company_id

    async def admit_socket(self) -> None:
        """Refuse, with ``SocketRefused``, a task socket the deployment may not open."""


def installed_extension(connection: HTTPConnection) -> GatewayExtension:
    """The extension `create_app` installed on the app serving this request or socket."""
    extension: GatewayExtension = connection.app.state.extension
    return extension
